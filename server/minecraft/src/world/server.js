// 世界API（docs/games/world-api-ja.md）。シエルの中核が、どのゲームとも同じ形の HTTP で体を動かす入口。
// - 体を動かせるのは 1 つだけ（MCP・WebSocket の会話も合わせて）。受け持ちは main.js の claim・release が決める。
// - 操作は Mindcraft の命令 1 つ。調べる命令はすぐ答え、動く命令は BodyCommands の作業として走らせる。
// - 体の知らせ（作業の受付・終わり、被ダメージ、チャット…）は番号付きの出来事として残し、呼ぶ側が読む。
import http from 'node:http';
import { randomUUID, timingSafeEqual } from 'node:crypto';
import { parseCommandMessage, executeCommand } from '../vendor/mindcraft/src/agent/commands/index.js';
import { BlockView } from '../state.js';
import { describeDrops } from './drops.js';
import { describeMaterials, describeFurnace } from './materials.js';
import { heldRecipeText } from './recipe-query.js';
import { craftSummary } from './crafting.js';
import { placementLogView, placementSummary, placementTrail, reviewPlacements } from './placement.js';
import { actionSummary, collectionSummary, inventoryDelta } from './collection.js';
import { PickupProbe } from './pickup-probe.js';
import { EventLog } from './events.js';
import { check, PREDICATES } from './checks.js';
import { allowedCommands } from './docs.js';
import { lintSkill, runSkill, SKILL_NAME } from './skills.js';

const MAX_BODY = 400 * 1024;
const MAX_WAIT_MS = 120_000;
const MAX_EVENTS_WAIT_MS = 30_000;
const STOP_WAIT_MS = 8_000;
const TEXT = /^[^"\n\r]{0,200}$/;

// 体の知らせを受ける、会話の代わり（main.js の link と同じ形：readyState・bodyScope・send）
export class WorldSession {
  constructor(bot) {
    this.bot = bot;
    this.blockView = new BlockView();
    this.token = randomUUID();
    this.bodyScope = randomUUID();
    this.readyState = 1;
    this.events = new EventLog();
    this.nextId = 0;
    this.results = new Map();
    this.state = null;
    this.body = null;
    this.seen = Date.now();
    this.excluded = [];      // この受け持ちで使わない操作（join で決める。例：遊びと比べる課題で obtainItem を外す）
    this.skill = null;       // 走っている技のスクリプト {id, name, cancel}
    this.nextSkill = 0;
    this.skillActs = new Map();   // 技の中で送った操作の action_id → 技の番号
  }

  send(raw) {
    let m;
    try { m = JSON.parse(raw); } catch { return; }
    const { v, type, id, command_scope, ...rest } = m;
    if (type === 'state') this.state = rest;
    else if (type === 'body') this.body = rest;
    else if (type === 'accepted') this.events.push('action_accepted', { action_id: id });
    else if (type === 'started') {
      if (this.probe && (this.runner.current?.collection || this.runner.current?.breakAt)) this.probe.start(id);
      this.events.push('action_started', { action_id: id });
    }
    else if (type === 'done') {
      const result = { ok: Boolean(rest.ok), ...(rest.reason ? { reason: rest.reason } : {}), ...(rest.detail ? { detail: rest.detail } : {}),
        ...(rest.note?.output !== undefined ? { output: rest.note.output } : {}) };
      if (result.ok && rest.note?.arrival_sync) result.arrival_sync = rest.note.arrival_sync;
      if (result.ok && rest.note?.movement) {
        result.movement = rest.note.movement;
        // GoalNear can finish in an adjacent cell. Preserve the raw command log for diagnostics.
        const { destination, feet } = result.movement;
        const target = destination.join(', ');
        const report = '移動先の指定 (' + target + ')。終了時の足元のマスは' +
          (feet ? '(' + feet.join(', ') + ')' : '未確認') + '。';
        // Mindcraft reports its preliminary path before goto applies the walking constraint.
        const raw = String(result.output ?? '');
        const output = result.movement.pickup_walk
          ? raw.replace(/^(?:Found destructive path\.|Path not found, but attempting to navigate anyway using destructive movements\.)\r?$/m,
            '落下物の近くへの移動は掘削と足場設置を使わずに試みた。')
          : raw;
        const reached = 'You have reached at ' + target + '.';
        result.summary = '操作 #' + id + '：' +
          (output.includes(reached) ? output.replace(reached, report) : output + '\n' + report).trim();
      }
      if (result.ok && rest.note?.door_sync) result.door_sync = rest.note.door_sync;
      if (result.ok && rest.note?.break_drop_sync) {
        result.break_drop_sync = rest.note.break_drop_sync;
        const { appeared, item } = result.break_drop_sync;
        if (appeared && item) {
          // The entity can move after spawning. Use the live observation for its location.
          result.summary = `操作 #${id} が終わった。結果：${result.output ?? ''}`.trimEnd()
            + `\n${item} の落下物が出現した。落ちている品はその位置へ移動して触れると拾える。collectBlocks は周囲のブロックを新たに掘る操作。`;
        }
      }
      if (result.ok && rest.note?.break_sync) result.break_sync = rest.note.break_sync;
      if (result.ok && rest.note?.smelt_sync) result.smelt_sync = rest.note.smelt_sync;
      if (result.ok && rest.note?.placement) {
        result.placement = rest.note.placement;
        result.summary = '操作 #' + id + '：' + placementSummary(result.placement) + '。';
        if (result.placement.status === 'unknown' || (result.placement.status === 'not_placed' && !result.placement.reason))
          result.summary += '\n' + (result.output ?? '');
      }
      if (result.ok && (rest.note?.collection || rest.note?.craft)) {
        if (rest.note.craft) result.craft = rest.note.craft;
        else result.collection = rest.note.collection;
        result.changed = rest.note.changed ?? null;
        if (result.craft?.reason === 'missing_table') {
          const table = this.blockView.nearestTable(this.bot?.());
          if (table) result.craft.known_table = table;
        }
        const report = result.craft ? craftSummary(result) : collectionSummary(result);
        // Keep raw output for diagnostics, but do not mix the default recipe with the selected variant.
        const evidence = result.craft?.materials ? { changed: result.changed, output: '' } : result;
        result.summary = actionSummary(id, report, evidence).trimEnd();
      }
      this.probe?.finish(id, result.ok);
      this.results.set(id, result);
      if (this.results.size > 200) this.results.delete(this.results.keys().next().value);
      const inSkill = this.skillActs.get(id);
      this.events.push('action_done', { action_id: id, ...result, ...(inSkill ? { in_skill: inSkill } : {}) });
    } else if (type === 'error') this.events.push('action_error', { ...(id !== undefined ? { action_id: id } : {}), reason: rest.reason });
    else if (type === 'event') {
      const { kind, ...data } = rest;
      this.events.push(String(kind), data);
    }
  }

  close() {
    this.probe?.close();
    this.readyState = 3;
    this.events.wakeAll();
  }
}

const sameToken = (a, b) => {
  const x = Buffer.from(String(a ?? '')), y = Buffer.from(String(b ?? ''));
  return x.length === y.length && timingSafeEqual(x, y);
};

// {action, args} か {command: "!name(...)"} を Mindcraft の命令の文へ。形が違えば error
export function commandText(body, allowed) {
  let text;
  if (typeof body?.command === 'string') text = body.command.trim();
  else if (typeof body?.action === 'string' && /^[A-Za-z]{1,40}$/.test(body.action)) {
    const args = body.args ?? [];
    if (!Array.isArray(args) || args.length > 8) return { error: 'bad_args' };
    const parts = [];
    for (const a of args) {
      if (typeof a === 'number' && Number.isFinite(a)) parts.push(String(a));
      else if (typeof a === 'boolean') parts.push(String(a));
      else if (typeof a === 'string' && TEXT.test(a)) parts.push(`"${a}"`);
      else return { error: 'bad_args', detail: 'arguments are numbers, booleans or strings without double quotes' };
    }
    text = `!${body.action}${parts.length ? `(${parts.join(', ')})` : ''}`;
  } else return { error: 'bad_request', detail: 'send {action, args} or {command}' };
  if (text.length > 400) return { error: 'bad_args' };
  const name = text.match(/^!(\w+)/)?.[0];
  const known = name && allowed.find(c => c.name === name);
  if (!known) return { error: 'unknown_action', detail: name ?? text.slice(0, 40) };
  const items = name === '!craftItems';
  if (items && (!/^!craftItems\(\s*["']?\w+["']?\s*,\s*\d+\s*\)$/.test(text) ||
      (body.action && !Number.isSafeInteger(body.args?.[1])))) return { error: 'bad_args' };
  const parsed = parseCommandMessage(items ? text.replace(/^!craftItems/, '!craftRecipe') : text);
  if (typeof parsed === 'string') return { error: 'bad_args', detail: parsed };
  return { text, name, query: known.query, collection: name === '!collectBlocks' ? parsed.args : null,
    placement: name === '!placeBlockAt' || name === '!placeHere' ? parsed.args : null,
    recipeQuery: name === '!getCraftingPlan' ? parsed.args : null,
    smelt: name === '!smeltItem' ? parsed.args : null,
    useOnDrop: name === '!useOn' && ['item', 'dropped_item'].includes(String(parsed.args[1]).toLowerCase()),
    destination: name === '!goToCoordinates' ? parsed.args.slice(0, 3) : null,
    breakAt: name === '!breakBlockAt' ? parsed.args : null,
    useAt: name === '!useBlockAt' ? parsed.args : null,
    digDown: name === '!digDown' ? parsed.args[0] : null,
    checkShaft: name === '!goToSurface' && allowed.some(c => c.name === '!goToCoordinates'),
    craftItems: items ? parsed.args : null,
    craft: name === '!craftRecipe' ? parsed.args : null };
}

// deps: runner（MindcraftRunner）、bot()、observe()、references()、docs()、workspace、owner、world、
//       claim(session) → 受け持てたか、release(session)、blocked（止めてある命令）
export function createWorldApi(deps) {
  const { runner, log = () => {}, idleMs = 120_000, joinKey = null } = deps;
  let session = null;

  const exclusions = (s, inSkill = false) => inSkill ? s.excluded : (s?.directExcluded ?? []);
  const allowed = (s, inSkill) => allowedCommands([...(deps.blocked ?? []), ...exclusions(s, inSkill)], s?.craftItems, inSkill);

  function release(reason) {
    const s = session;
    if (!s) return;
    session = null;
    stopSkill(s, '受け持ちを終えた');
    s.close();
    deps.release(s);
    log(`世界APIの受け持ちを終えた（${reason}）`);
  }

  const idle = setInterval(() => {
    if (session && Date.now() - session.seen > idleMs) release('idle');
  }, Math.min(idleMs, 10_000));
  idle.unref?.();

  async function act(s, body, { inSkill = null } = {}) {
    const cmd = commandText(body, allowed(s, inSkill));
    if (cmd.error) return [400, cmd];
    if (!deps.bot()?.entity || !runner.agent) return [409, { error: 'not_spawned' }];
    if (cmd.query) {
      // The recipe query advertises obtainItem unless blocked. Keep the filter local to this session.
      const excluded = exclusions(s, inSkill);
      const agent = cmd.recipeQuery && excluded.length
        ? Object.assign(Object.create(runner.agent), { blocked_actions: [...runner.agent.blocked_actions, ...excluded] })
        : runner.agent;
      const local = cmd.recipeQuery && heldRecipeText(agent.bot, cmd.recipeQuery, s.craftItems);
      let output = local ?? await executeCommand(agent, cmd.text);
      if (cmd.recipeQuery && !local && typeof output === 'string')
        output = '標準レシピでの見積もり（代替材料によって必要数は変わります）\n' + output;
      return [200, { status: 'done', query: true, output: typeof output === 'string' ? output.slice(0, 8000) : output ?? '' }];
    }
    // A repeated production decision may cross the completion event. Its
    // original result is already queued for the loop's pending event cursor.
    const current = runner.current;
    const production = Boolean(cmd.craft || cmd.craftItems) || cmd.name === '!smeltItem';
    if (!inSkill && !s.skill && !runner.pending && body.reuse_action_id === s.nextId) {
      const sameProduction = production && s.lastProduction === cmd.text;
      const result = sameProduction && s.results.get(s.nextId);
      if (!current && result?.ok) {
        return [202, { action_id: s.nextId, status: 'done', reused: true, result }];
      }
      if (current?.scope === s.bodyScope && current.id === s.nextId &&
          current.phase === 'running' && !current.token.cancelled && !s.skillActs.has(current.id) &&
          (sameProduction || (cmd.collection && current.collection &&
           current.collection.length === cmd.collection.length &&
           current.collection.every((value, i) => value === cmd.collection[i])))) {
        return [202, { action_id: current.id, status: 'running', reused: true }];
      }
    }
    if (!inSkill) stopSkill(s, '次の操作で止めた');
    const id = ++s.nextId;
    s.lastProduction = !inSkill && production ? cmd.text : null;
    s.probe?.beforeAction(cmd.name, id);
    if (inSkill) s.skillActs.set(id, inSkill);
    const done = runner.start({ type: 'do', id, skill: 'command', args: { text: cmd.text }, inSkill,
      collection: cmd.collection, breakAt: cmd.breakAt, useAt: cmd.useAt, destination: cmd.destination, useOnDrop: cmd.useOnDrop,
      centerBlock: cmd.name === '!lookAtPosition' ? !s.upstreamView : undefined,
      placement: cmd.placement, craft: cmd.craft,
      craftItems: cmd.craftItems, smelt: cmd.smelt, digDown: cmd.digDown, checkShaft: cmd.checkShaft, scope: s.bodyScope });
    if (inSkill) {
      await done;
      s.skillActs.delete(id);
      return [200, s.results.get(id) ?? { ok: false, reason: 'no_result' }];
    }
    const wait = Math.min(Math.max(Number(body.wait_ms) || 0, 0), MAX_WAIT_MS);
    if (wait > 0) {
      let timer;
      await Promise.race([done, new Promise(r => { timer = setTimeout(r, wait); })]);
      clearTimeout(timer);
    }
    const result = s.results.get(id);
    return [202, { action_id: id, status: result ? 'done' : 'running', ...(result ? { result } : {}) }];
  }

  function stopSkill(s, reason) {
    if (s.skill) { s.skill.cancel(reason); s.skill = null; }
  }

  // 作業場の技のスクリプトを動かす。受け付けたらすぐ run_id を返し、終わりは出来事 skill_done で知らせる
  async function run(s, body) {
    const name = body?.skill;
    if (typeof name !== 'string' || !SKILL_NAME.test(name)) return [400, { error: 'bad_skill' }];
    const args = body?.args ?? {};
    if (!args || typeof args !== 'object' || Array.isArray(args) || JSON.stringify(args).length > 2000) return [400, { error: 'bad_args' }];
    if (!deps.workspace?.available) return [503, { error: 'workspace_unavailable' }];
    const file = await deps.workspace.read(`game/skills/${name}.js`);
    if (file.error || file.content === null) return [404, { error: 'no_skill', detail: name }];
    const problem = lintSkill(file.content);
    if (problem) return [400, { error: 'bad_skill_code', detail: problem }];
    if (!deps.bot()?.entity || !runner.agent) return [409, { error: 'not_spawned' }];
    s.lastProduction = null;
    stopSkill(s, '次の技で止めた');
    const id = ++s.nextSkill;
    const trail = [];   // 技の中の操作と結果の文（最後の12件）。結果の文に失敗の理由が書かれていることがある
    const placements = [];
    const note = (action, args, out) => {
      if (out.placement) placements.push(out.placement);
      const output = out.placement ? placementTrail(action, args, out)
        : out.craft?.materials ? craftSummary(out) : out.output;
      trail.push({ action, args, ...out, ...(typeof output === 'string' ? { output: output.replace(/^Action output:\n/, '').trim().slice(0, 240) } : {}) });
      if (trail.length > 12) trail.shift();
      return out;
    };
    // 持ち物の増減。操作が「終わった」と答えても、作れていないことがあるので、技はこれで確かめられる
    const snapshot = () => {
      try {
        const items = deps.observe()?.inventory;
        return items && typeof items === 'object' ? { ...items } : null;
      } catch { return null; }
    };
    const inventory = () => snapshot() ?? {};
    const host = {
      act: async (action, args) => {
        if (s.skill?.id !== id) return { ok: false, error: 'stopped' };
        const before = inventory();
        const [status, r] = await act(s, { action, args }, { inSkill: id });
        if (status === 200 && r.query) return { ok: true, output: r.output };
        if (status === 200) return note(action, args, { ok: Boolean(r.ok), output: r.output ?? '', changed: r.changed ?? inventoryDelta(before, inventory()),
          ...(r.placement ? { placement: r.placement } : {}),
          ...(r.craft ? { craft: r.craft } : {}), ...(r.collection ? { collection: r.collection } : {}), ...(r.reason ? { reason: r.reason } : {}) });
        return note(action, args, { ok: false, error: r.error, ...(r.detail ? { detail: r.detail } : {}) });
      },
      observe: () => deps.observe(),
      check: (predicate, a) => check(deps.bot(), { predicate, args: a }, { owner: deps.owner }),
      place: async (p) => {
        const f = await deps.workspace.read('world/places.json');
        let places = {};
        try { places = JSON.parse(f.content ?? '{}') ?? {}; } catch { places = {}; }
        const q = places[p];
        return q && Number.isFinite(q.x) ? { x: q.x, y: q.y, z: q.z } : null;
      },
    };
    const inventory_before = snapshot();
    const handle = runSkill(file.content, args, host);
    s.skill = { id, name, cancel: handle.cancel };
    const execution = { run_id: id, skill: name, version: file.version };
    s.events.push('skill_started', execution);
    void handle.done.then(r => {
      if (s.skill?.id === id) s.skill = null;
      const { done: _, ...out } = r;
      s.events.push('skill_done', { ...execution, ...out, ...reviewPlacements(placements), ...placementLogView(out, trail),
        trail, inventory_before, inventory_after: snapshot() });
    });
    return [202, { run_id: id, status: 'running', version: file.version }];
  }

  async function stop(s) {
    s.lastProduction = null;
    stopSkill(s, '止めた');
    let timer;
    await Promise.race([runner.stop('stopped', undefined, s.bodyScope), new Promise(r => { timer = setTimeout(r, STOP_WAIT_MS); })]);
    clearTimeout(timer);
    return [200, { stopped: !runner.current && !runner.pending, blocked: runner.blocked }];
  }

  // 博士の居場所（見える所にいれば）。近くの人の一覧は近さで切るので、別に出す
  function ownerSeen() {
    const b = deps.bot();
    const e = deps.owner && b?.players?.[deps.owner]?.entity;
    if (!e || !b?.entity) return { name: deps.owner, visible: false };
    const r = v => Math.round(v * 10) / 10;
    return { name: deps.owner, visible: true, pos: { x: r(e.position.x), y: r(e.position.y), z: r(e.position.z) },
      distance: r(e.position.distanceTo(b.entity.position)) };
  }

  function observe(s) {
    const st = deps.observe();
    const recent = s.materials === 'materials-recent' ? s.results.get(s.nextId)?.placement?.target : null;
    const surroundings = st?.connected === false ? '' : [
      describeDrops(deps.bot()), s.materials && describeMaterials(deps.bot(), recent),
      s.furnaceView && describeFurnace(deps.bot(), s.furnaceView === 'furnace-light'),
    ].filter(Boolean).join('\n');
    s.probe?.observe(surroundings);
    return [200, { world: deps.world, owner: deps.owner, ...st, ...(surroundings && { surroundings }), owner_seen: ownerSeen(), references: deps.references?.() ?? null,
      last_result: runner.last ?? null, events_next: s.events.seq, ...(s.skill ? { skill_running: s.skill.name } : {}) }];
  }

  async function workspace(method, rel, body, params) {
    const ws = deps.workspace;
    if (!ws?.available) return [503, { error: 'workspace_unavailable' }];
    if (params.has('version') || params.has('history')) {
      if (method !== 'GET' || params.size !== 1 || (params.has('history') && params.get('history') !== '1'))
        return [400, { error: 'bad_version' }];
      const result = await ws.skillHistory(rel, params.get('version'));
      return [result.error === 'no_version' ? 404 : result.error ? 400 : 200, result];
    }
    if (!rel) return method === 'GET' ? [200, await ws.list()] : [405, { error: 'method' }];
    let r;
    if (method === 'GET') r = await ws.read(rel);
    else if (method === 'PUT') {
      const skill = rel.match(/^game\/skills\/([^/]+)\.js$/);
      if (rel.endsWith('.js') && (!skill || !SKILL_NAME.test(skill[1]))) return [400, { error: 'bad_path', detail: 'skills are game/skills/<name>.js' }];
      const problem = skill ? lintSkill(body?.content) : null;
      if (problem) return [400, { error: 'bad_skill_code', detail: problem }];
      r = await ws.write(rel, body?.content, body?.base_version ?? null);
    }
    else if (method === 'POST') r = await ws.append(rel, body?.records);
    else return [405, { error: 'method' }];
    return [r.error === 'conflict' ? 409 : r.error ? 400 : 200, r];
  }

  async function route(req, url, body) {
    const p = url.pathname;
    const m = req.method;
    if (m === 'GET' && p === '/health') return [200, { ok: true, joined: Boolean(session), spawned: Boolean(deps.bot()?.entity) }];
    const bearer = (req.headers.authorization ?? '').replace(/^Bearer\s+/i, '');
    // 受け持っている呼び手には、その受け持ちで使える操作だけを見せる
    const mine = session && sameToken(bearer, session.token) ? session : null;
    if (m === 'GET' && (p === '/docs' || p === '/api.md')) return [200, deps.docs(exclusions(mine), mine?.craftItems), 'text/markdown; charset=utf-8'];
    // 操作の一覧をデータで（呼ぶ側が決定の形を閉じた選択肢にできるように）。説明は /docs
    if (m === 'GET' && p === '/actions') return [200, {
      check_args: Object.fromEntries(Object.entries(PREDICATES).map(([name, p]) => [name, p.forms])),
      checks: Object.keys(PREDICATES), capabilities: deps.workspace?.available ? ['workspace', 'skills'] : [],
      actions: allowed(mine).map(c => ({ name: c.name.slice(1), query: c.query,
      params: Object.entries(c.params ?? {}).map(([name, q]) => ({ name, type: q.type })) })) }];
    if (m === 'POST' && p === '/join') {
      if (joinKey && !sameToken(bearer, joinKey)) return [401, { error: 'unauthorized' }];
      const exclude = body?.exclude ?? [];
      const direct = body?.exclude_direct ?? [];
      const valid = names => Array.isArray(names) && names.length <= 40 &&
        names.every(x => typeof x === 'string' && /^[A-Za-z]{1,40}$/.test(x));
      if (!valid(exclude) || !valid(direct)) {
        return [400, { error: 'bad_exclude' }];
      }
      if (session) return [409, { error: 'busy' }];
      const s = new WorldSession(deps.bot);
      s.craftItems = body?.craft_items === true;
      s.excluded = exclude.map(x => `!${x}`);
      s.directExcluded = [...s.excluded, ...direct.map(x => `!${x}`)];
      if (!deps.claim(s)) return [409, { error: 'busy' }];
      session = s;
      if (['materials', 'materials-recent'].includes(body?.diagnostics) && deps.bot()?.entity)
        s.materials = body.diagnostics;
      if (['furnace-light', 'furnace-position'].includes(body?.diagnostics) && deps.bot()?.entity)
        s.furnaceView = body.diagnostics;
      if (body?.diagnostics === 'upstream-view' && deps.bot()?.entity) s.upstreamView = true;
      if (body?.diagnostics === 'pickup' && deps.bot()?.entity) {
        s.runner = runner;
        s.probe = new PickupProbe(deps.bot(), s.events);
      }
      log('世界APIが体を受け持った');
      return [200, { token: s.token, world: deps.world, owner: deps.owner, docs: '/docs', events_after: 0, ...(s.craftItems && { craft_items: true }),
        ...(s.upstreamView && { diagnostics: 'upstream-view' }),
        ...(s.materials && { diagnostics: s.materials }),
        ...(s.furnaceView && { diagnostics: s.furnaceView }),
        reusable_actions: ['collectBlocks', s.craftItems ? 'craftItems' : 'craftRecipe', 'smeltItem'], ...(s.probe && {
        diagnostics: 'pickup', immediate_dig: process.env.CIEL_BENCH_IMMEDIATE_DIG === '1',
        idle_pickup: deps.bot().modes?.isOn('item_collecting'),
      }) }];
    }
    const s = session;
    if (!s || !sameToken(bearer, s.token)) return [401, { error: 'unauthorized' }];
    s.seen = Date.now();
    if (m === 'POST' && p === '/leave') { release('leave'); return [200, { ok: true }]; }
    if (m === 'GET' && p === '/observe') return observe(s);
    if (m === 'POST' && p === '/act') return act(s, body);
    if (m === 'POST' && p === '/stop') return stop(s);
    if (m === 'POST' && p === '/run') return run(s, body);
    if (m === 'GET' && p === '/events') {
      const after = Math.max(Number(url.searchParams.get('after')) || 0, 0);
      const wait = Math.min(Math.max(Number(url.searchParams.get('wait_ms')) || 0, 0), MAX_EVENTS_WAIT_MS);
      const limit = Math.min(Math.max(Number(url.searchParams.get('limit')) || 100, 1), 500);
      const r = await s.events.wait(after, wait, limit);
      s.seen = Date.now();
      return [200, r];
    }
    if (m === 'POST' && p === '/check') {
      const r = check(deps.bot(), body, { owner: deps.owner });
      return [r.error ? 400 : 200, r];
    }
    if (p === '/workspace' || p.startsWith('/workspace/')) return workspace(m, decodeURIComponent(p.slice('/workspace/'.length)), body, url.searchParams);
    return [404, { error: 'not_found' }];
  }

  async function handle(req, res) {
    let status = 500, out = { error: 'internal' }, type = 'application/json';
    try {
      const url = new URL(req.url, 'http://world');
      let body = null;
      if (req.method === 'POST' || req.method === 'PUT') {
        const chunks = [];
        let size = 0;
        for await (const c of req) {
          size += c.length;
          if (size > MAX_BODY) { status = 413; out = { error: 'too_large' }; throw null; }
          chunks.push(c);
        }
        const raw = Buffer.concat(chunks).toString('utf8');
        if (raw) {
          try { body = JSON.parse(raw); } catch { status = 400; out = { error: 'bad_json' }; throw null; }
        }
      }
      [status, out, type = type] = await route(req, url, body);
    } catch (e) {
      if (e !== null) log('世界APIのエラー', e?.message ?? e);
    }
    const text = typeof out === 'string' ? out : JSON.stringify(out);
    res.writeHead(status, { 'content-type': type, 'cache-control': 'no-store' });
    res.end(text);
  }

  const server = http.createServer((req, res) => { void handle(req, res); });
  return {
    server,
    get session() { return session; },
    listen(port, host) {
      return new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(port, host, () => { log(`世界APIを待つ http://${host}:${server.address().port}`); resolve(server.address().port); });
      });
    },
    release,
    close() { clearInterval(idle); release('closed'); server.close(); },
  };
}
