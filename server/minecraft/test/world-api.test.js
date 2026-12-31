import test from 'node:test';
import { EventEmitter } from 'node:events';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import pf from 'mineflayer-pathfinder';
import { Vec3 } from 'vec3';
import { depthBeforeBedrock, shaftExit, syncDirectDig } from '../src/world/dig-sync.js';
import { BodyCommands } from '../src/body-command.js';
import { message } from '../src/protocol.js';
import { createWorldApi, commandText } from '../src/world/server.js';
import { describeMaterials } from '../src/world/materials.js';
import { awaitSmeltOutput, smeltShortage } from '../src/world/smelting.js';
import { allowedCommands, worldDocs } from '../src/world/docs.js';
import { craftReport, craftSummary, itemCraft, materialEvidence } from '../src/world/crafting.js';
import { closeActionWindow } from '../src/mindcraft/runtime.js';
import { beginPlacement, placementReport, placementSummary, placementTrail, placementLogView, placementObstacle, reviewPlacements } from '../src/world/placement.js';
import { awaitArrivalPickup, awaitBreakPickup, awaitLastPickup, collectionReport, inventoryDelta } from '../src/world/collection.js';
import { EventLog } from '../src/world/events.js';
import { worldId } from '../src/world-id.js';
import { Workspace } from '../src/world/workspace.js';
import { check, PREDICATES } from '../src/world/checks.js';
import { useVersion } from '../src/vendor/mindcraft/src/utils/mcdata.js';

useVersion('1.21.11');

test('world looks center cells by default and the upstream trial does not leak', async () => {
  const modes = [];
  const w = await setup({ run: async c => { modes.push(Boolean(c.centerBlock)); return { ok: true }; } });
  try {
    for (const diagnostics of ['upstream-view', undefined]) {
      const { json } = await w.call('POST', '/join', { diagnostics });
      assert.equal(json.diagnostics, diagnostics);
      w.setToken(json.token);
      await w.call('POST', '/act', { action: 'lookAtPosition', args: [3, 65, 0], wait_ms: 1000 });
      await w.call('POST', '/leave');
    }
    assert.deepEqual(modes, [false, true]);
  } finally { await w.close(); }
});

test('coordinate result reports actual feet without losing raw output or pickup evidence', async () => {
  const output = 'Action output:\nFound non-destructive path.\nYou have reached at 0, 64, -3.\n';
  const w = await setup({ run: async c => ({ ok: true, note: { output, arrival_sync: { gained: true },
    movement: { destination: c.destination, feet: [0, 64, -2] } } }) });
  try {
    await w.join();
    const r = await w.call('POST', '/act', { action: 'goToCoordinates', args: [0, 64, -3, 1], wait_ms: 1000 });
    const [done] = await events(w, 'action_done');
    assert.deepEqual(r.json.result.movement, { destination: [0, 64, -3], feet: [0, 64, -2] });
    assert.equal(r.json.result.summary, done.summary);
    assert.equal(done.output, output);
    assert.deepEqual(done.arrival_sync, { gained: true });
    assert.ok(done.summary.includes('Found non-destructive path.'));
    assert.ok(done.summary.includes('移動先の指定 (0, 64, -3)。終了時の足元のマスは(0, 64, -2)。'));
    assert.doesNotMatch(done.summary, /You have reached/);
  } finally { await w.close(); }
});

test('pickup walk preserves the preliminary path log only in raw output', async () => {
  const output = 'Found destructive path.\nPathfinding stopped: No path.';
  const w = await setup({ run: async c => ({ ok: true, note: { output,
    movement: { destination: c.destination, feet: [0, 64, 0], pickup_walk: true } } }) });
  try {
    await w.join();
    const r = await w.call('POST', '/act', { action: 'goToCoordinates', args: [3, 66, 0, 1], wait_ms: 1000 });
    assert.equal(r.json.result.output, output);
    assert.doesNotMatch(r.json.result.summary, /destructive/);
    assert.match(r.json.result.summary, /Pathfinding stopped/);
    assert.match(r.json.result.summary, /掘削と足場設置/);
  } finally { await w.close(); }
});

function fakeBot() {
  return {
    entity: { position: new Vec3(10, 64, -5) },
    health: 18,
    players: { Hakase: { entity: { position: new Vec3(12, 64, -5) } } },
    inventory: { items: () => [{ name: 'oak_log', count: 5 }, { name: 'oak_log', count: 3 }] },
    blockAt: (p) => (p.floored(), p.x === 10 && p.y === 63 && p.z === -5 ? { name: 'grass_block' } : null),
  };
}

async function setup({ claim = () => true, run, observe } = {}) {
  let link = null;
  const send = (type, fields) => {
    if (fields?.command_scope && fields.command_scope !== link?.bodyScope) return;
    if (link?.readyState === 1) link.send(message(type, fields));
  };
  const runner = new BodyCommands({ report: send, run: run ?? (async c => ({ ok: true, note: { output: `ran ${c.args.text}` } })) });
  runner.agent = {};
  const bot = Object.assign(new EventEmitter(), fakeBot(), { entities: {} });
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'ciel-world-'));
  const released = [];
  const api = createWorldApi({
    runner, bot: () => bot, observe: observe ?? (() => ({ position: [10, 64, -5] })), references: () => [], docs: () => '# docs',
    workspace: new Workspace({ root, game: 'minecraft', world: 'w1' }), owner: 'Hakase', world: 'w1', blocked: [],
    claim: (s) => { if (!claim(s)) return false; link = s; return true; },
    release: (s) => { released.push(s); runner.stop('unlinked'); if (link === s) link = null; },
  });
  const port = await api.listen(0, '127.0.0.1');
  const base = `http://127.0.0.1:${port}`;
  let token = null;
  const call = async (method, p, body, auth = true) => {
    const r = await fetch(base + p, { method, headers: { 'content-type': 'application/json', ...(auth && token ? { authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body) });
    const text = await r.text();
    let json = null;
    try { json = JSON.parse(text); } catch {}
    return { status: r.status, json, text };
  };
  const join = async () => { const r = await call('POST', '/join'); token = r.json?.token; return r; };
  return { api, call, join, runner, root, bot, released, close: () => api.close(), setToken: t => { token = t; } };
}

test('docs and health need no token; everything else does', async () => {
  const w = await setup();
  try {
    assert.equal((await w.call('GET', '/docs')).text, '# docs');
    assert.equal((await w.call('GET', '/health')).json.joined, false);
    const { actions, checks, check_args, capabilities } = (await w.call('GET', '/actions')).json;
    assert.deepEqual(Object.keys(check_args), checks);
    assert.deepEqual(check_args.inventory_at_least, [{ item: 'string', count: 'integer' }]);
    assert.ok(check_args.near_player.some(fields => !('player' in fields)));
    assert.ok(checks.includes('inventory_at_least'));
    assert.deepEqual(capabilities, ['workspace', 'skills']);
    assert.deepEqual(actions.find(a => a.name === 'collectBlocks'), { name: 'collectBlocks', query: false, params: [{ name: 'type', type: 'BlockName' }, { name: 'num', type: 'int' }] });
    assert.equal(actions.find(a => a.name === 'inventory').query, true);
    assert.equal(actions.some(a => a.name === 'newAction'), false);
    assert.equal((await w.call('GET', '/observe')).status, 401);
    const j = await w.join();
    assert.equal(j.status, 200);
    assert.equal(j.json.world, 'w1');
    const seen = (await w.call('GET', '/observe')).json;
    assert.deepEqual(seen.owner_seen, { name: 'Hakase', visible: true, pos: { x: 12, y: 64, z: -5 }, distance: 2 });
    w.setToken('wrong');
    assert.equal((await w.call('GET', '/observe')).status, 401);
  } finally { w.close(); }
});

test('only one caller holds the body, and a busy body refuses', async () => {
  const w = await setup();
  try {
    assert.equal((await w.join()).status, 200);
    assert.equal((await w.call('POST', '/join', undefined, false)).status, 409);
    assert.equal((await w.call('POST', '/leave')).status, 200);
    assert.equal(w.released.length, 1);
    assert.equal((await w.join()).status, 200);
  } finally { w.close(); }
  const busy = await setup({ claim: () => false });
  try { assert.equal((await busy.join()).status, 409); } finally { busy.close(); }
});

test('an action runs as one body command and reports its output as events', async () => {
  const w = await setup();
  try {
    await w.join();
    const r = await w.call('POST', '/act', { action: 'collectBlocks', args: ['oak_log', 4], wait_ms: 2000 });
    assert.equal(r.status, 202);
    assert.equal(r.json.status, 'done');
    assert.equal(r.json.result.output, 'ran !collectBlocks("oak_log", 4)');
    const e = await w.call('GET', '/events?after=0');
    assert.deepEqual(e.json.events.map(x => x.kind), ['action_accepted', 'action_started', 'action_done']);
    assert.equal(e.json.events[2].action_id, r.json.action_id);
    assert.equal(e.json.next, e.json.events[2].seq);
  } finally { w.close(); }
});

test('observation separates nearby drops from inventory and limits them by distance', async () => {
  const w = await setup();
  try {
    w.setToken((await w.call('POST', '/join', {})).json.token);
    const observe = async () => (await w.call('GET', '/observe')).json.surroundings;
    const drop = (id, x, y = 64) => ({ id, name: 'item', position: new Vec3(x, y, -5),
      getDroppedItem: () => ({ name: 'stone', count: id }) });
    w.bot.entities = { 1: drop(1, 19), 2: { ...drop(2, 10), getDroppedItem() { throw Error(); } } };
    assert.equal(await observe(), undefined);
    w.bot.entities[3] = drop(3, 18);
    w.bot.entities[4] = drop(4, 9, 62);
    assert.match(await observe(), /stone ×4（-1, -2, 0）［座標 9, 62, -5］.*stone ×3（8, 0, 0）［座標 18, 64, -5］/);
    for (let i = 5; i < 10; i++) w.bot.entities[i] = drop(i, 11);
    const brief = await observe();
    assert.equal(brief.match(/stone/g).length, 6);
    assert.ok(!brief.includes('×3'));
  } finally { w.close(); }
});

test('material scan covers the whole sphere and bounds both ray checks and output', () => {
  const bot = fakeBot();
  const visited = new Set();
  bot.blockAt = (p, extra) => {
    if (extra === false) visited.add(p.toString());
    return { name: 'iron_ore' };
  };
  assert.equal(describeMaterials(bot), '');
  assert.equal(visited.size, 925);
  assert.ok(visited.has(bot.entity.position.offset(0, -6, 0).toString()));
  assert.ok(!visited.has(bot.entity.position.offset(0, -6, 1).toString()));
  let candidates = 0;
  bot.blockAt = (p, extra) => {
    if (extra === false) candidates++;
    return { name: 'bricks' };
  };
  assert.equal(describeMaterials(bot), '');
  assert.equal(candidates, 48);
  let target;
  bot.blockAt = (p, extra) => {
    if (extra === false) target = p;
    return { name: 'bricks', boundingBox: 'empty' };
  };
  bot.world = { raycast: () => ({ position: target }) };
  assert.equal(describeMaterials(bot).match(/\(/g).length, 16);
});

test('recent placement can replace the last visible cell but cannot reveal a hidden or stale block', async () => {
  const w = await setup({ run: async c => {
    const [item, ...target] = c.placement;
    return { ok: true, note: { placement: { item, target, status: 'placed' } } };
  } });
  try {
    const { bot } = w;
    bot.entity.position = new Vec3(0.5, 64, 0.5);
    const target = new Vec3(3, 64, 3);
    let candidate, hidden = false, material = 'oak_planks';
    bot.blockAt = (p, extra) => {
      if (extra === false) candidate = p;
      if (p.equals(target)) return { name: material };
      if (p.y === 63 && p.x >= -2 && p.x < 2 && p.z >= -2 && p.z < 2) return { name: 'stone_bricks' };
      return { name: 'air', boundingBox: 'empty' };
    };
    bot.world = { raycast: () => hidden && target.equals(candidate) ? null : { position: candidate } };
    const { json } = await w.call('POST', '/join', { diagnostics: 'materials-recent' });
    assert.equal(json.diagnostics, 'materials-recent');
    w.setToken(json.token);
    const view = async () => (await w.call('GET', '/observe')).json.surroundings;
    const original = await view();
    assert.ok(!original.includes('oak_planks'));
    await w.call('POST', '/act', { action: 'placeBlockAt', args: ['oak_planks', 3, 64, 3] });
    assert.equal((await events(w, 'action_done')).length, 1);
    const after = await view();
    assert.equal(after.match(/\(/g).length, 16);
    assert.ok(after.includes('oak_planks (3,64,3)'));
    hidden = true;
    assert.equal(await view(), original);
    hidden = false;
    material = 'glass';
    assert.ok((await view()).includes('glass (3,64,3)'));
    material = 'air';
    assert.equal(await view(), original);
  } finally { await w.close(); }
});

test('the furnace trial reports only the visible position and optional lit state', async () => {
  for (const diagnostics of ['furnace-position', 'furnace-light']) {
    const w = await setup();
    try {
      const { bot } = w;
      bot.entity.position = new Vec3(0.5, 64, 0.5);
      const pos = new Vec3(2, 64, 0);
      let lit = true;
      bot.blockAt = p => p.equals(pos)
        ? { name: 'furnace', getProperties: () => ({ lit }) }
        : { name: 'air', boundingBox: 'empty' };
      bot.world = { raycast: () => ({ position: pos }) };
      const { json } = await w.call('POST', '/join', { diagnostics });
      assert.equal(json.diagnostics, diagnostics);
      w.setToken(json.token);
      const view = async () => (await w.call('GET', '/observe')).json.surroundings ?? '';
      const prefix = '見えるかまど（x,y,z）：furnace (2,64,0)';
      assert.equal(await view(), prefix + (diagnostics === 'furnace-light' ? ' 点火中。' : '。'));
      lit = false;
      assert.equal(await view(), prefix + (diagnostics === 'furnace-light' ? ' 消火中。' : '。'));
      bot.world.raycast = () => ({ position: pos.offset(-1, 0, 0) });
      assert.equal(await view(), '');
    } finally { await w.close(); }
  }
});

test('material view only shows visible cells on an opted-in session', async () => {
  const w = await setup();
  try {
    const { bot } = w;
    bot.entity.position = new Vec3(0.5, 64, 0.5);
    const wall = new Vec3(1, 64, 3);
    const behind = wall.offset(0, 0, 1);
    const floor = new Vec3(-3, 63, -1);
    bot.blockAt = p => {
      if (p.equals(wall) || p.equals(behind)) return { name: 'stone_bricks' };
      if (p.equals(floor)) return { name: 'oak_planks' };
      return { name: 'air', boundingBox: 'empty' };
    };
    bot.world = { raycast: (_, dir) => ({ position: dir.x < 0 ? floor : wall }) };
    const { json } = await w.call('POST', '/join', { diagnostics: 'materials' });
    assert.equal(json.diagnostics, 'materials');
    w.setToken(json.token);
    const view = async () => (await w.call('GET', '/observe')).json.surroundings;
    assert.equal(await view(), '見える建材の位置（x,y,z）：stone_bricks (1,64,3)、oak_planks (-3,63,-1)。');
    await w.call('POST', '/leave');
    await w.join();
    assert.equal(await view(), undefined);
  } finally { await w.close(); }
});

test('pickup diagnostics separate consecutive direct digs and sample before movement', async () => {
  const w = await setup({ run: async c => {
    if (c.breakAt) w.bot.emit('diggingCompleted', { position: new Vec3(...c.breakAt) });
    else w.bot.emit('diggingCompleted', { position: new Vec3(1, 62, 1) });
    return { ok: true };
  } });
  try {
    w.bot.inventory.items = () => [];
    const joined = await w.call('POST', '/join', { diagnostics: 'pickup' });
    w.setToken(joined.json.token);
    const act = (action, args) => w.call('POST', '/act', { action, args, wait_ms: 1000 });
    const a = await act('breakBlockAt', [0, 62, 0]);
    const b = await act('breakBlockAt', [0, 62, 1]);
    await w.call('GET', '/observe');
    const move = await act('goToCoordinates', [0.5, 62, 1.5, 1]);
    assert.deepEqual((await events(w, 'pickup_dig')).map(e => e.action_id), [a.json.action_id, b.json.action_id, move.json.action_id]);
    const samples = await events(w, 'pickup_sample');
    const phases = id => samples.filter(e => e.action_id === id).map(e => e.phase);
    assert.deepEqual(phases(a.json.action_id), ['start', 'finish', 'before_action']);
    assert.deepEqual(phases(b.json.action_id), ['start', 'finish', 'observe', 'before_action', 'after_action']);
  } finally { await w.close(); }
});

test('pickup diagnostics sample an existing observation and the next movement without changing either', async () => {
  let count = 0;
  const w = await setup({ run: async c => {
    if (c.collection) {
      w.bot.collectBlock = { targets: { empty: false } };
      w.bot.emit('diggingCompleted', { position: new Vec3(10, 63, -5) });
      const goal = { entity: { name: 'item', id: 9, position: new Vec3(12, 64, -5) } };
      w.bot.emit('goal_updated', null);
      w.bot.emit('goal_updated', { entity: { name: 'player' } });
      w.bot.emit('goal_updated', goal);
      goal.entity.position.x++;
      w.bot.emit('goal_reached', goal);
      count = 7;
    }
    else {
      w.bot.pathfinder = { isBuilding: () => true };
      const block = { name: 'cobblestone', position: new Vec3(12, 63, -5) };
      w.bot.emit('blockUpdate', null, block);
      w.bot.emit('blockUpdate', block, block);
      w.bot.emit('blockUpdate', { name: 'air' }, { ...block, position: new Vec3(32, 63, -5) });
      w.bot.emit('blockUpdate', { name: 'air' }, block);
      w.bot.entity.position = new Vec3(14, 64, -5);
      w.bot.emit('playerCollect', w.bot.entity, { id: 4, getDroppedItem: () => ({ name: 'cobblestone' }) });
      count++;
    }
    return { ok: true };
  } });
  try {
    const b = w.bot;
    b.entity.id = 1;
    b.inventory.items = () => [{ name: 'cobblestone', count }];
    const joined = await w.call('POST', '/join', { diagnostics: 'pickup' });
    w.setToken(joined.json.token);
    assert.equal(joined.json.diagnostics, 'pickup');
    b.emit('playerCollect', b.entity, { id: 2 });
    assert.equal((await events(w, 'pickup_notice'))[0].action_id, null);
    const action = await w.call('POST', '/act', { action: 'collectBlocks', args: ['cobblestone', 8], wait_ms: 1000 });
    const [dug] = await events(w, 'pickup_dig');
    assert.equal(dug.plugin, true);
    assert.deepEqual((await events(w, 'pickup_approach')).map(e => e.position), [[12, 64, -5]]);
    const [arrival] = await events(w, 'pickup_arrive');
    assert.equal(arrival.entity, 9);
    assert.equal(arrival.action_id, action.json.action_id);
    assert.deepEqual(arrival.position, [13, 64, -5]);
    assert.deepEqual(arrival.bot_position, [10, 64, -5]);
    assert.deepEqual(dug.position, [10, 63, -5]);
    const drop = { name: 'item', id: 3, position: b.entity.position, getDroppedItem: () => ({ name: 'cobblestone', count: 1 }) };
    b.entities[3] = drop;
    b.emit('itemDrop', drop);
    await w.call('GET', '/observe');
    b.emit('playerCollect', { id: 2 }, drop);
    b.emit('playerCollect', b.entity, drop);
    count++;
    b.emit('entityGone', drop);
    b.emit('entityGone', drop);
    b.emit('entityGone', { id: 99 });
    assert.deepEqual((await events(w, 'pickup_gone')).map(e => e.entity), [3]);
    delete b.entities[3];
    await w.call('GET', '/observe');
    const next = await w.call('POST', '/act', { action: 'goToCoordinates', args: [14, 64, -5, 1], wait_ms: 1000 });
    const placements = await events(w, 'pickup_place');
    assert.equal(placements.length, 1);
    const [placed] = placements;
    assert.equal(placed.block, 'cobblestone');
    assert.equal(placed.building, true);
    assert.equal(placed.action_id, action.json.action_id);
    assert.equal(placed.during, next.json.action_id);
    assert.deepEqual(placed.position, [12, 63, -5]);
    const samples = await events(w, 'pickup_sample');
    assert.deepEqual(samples.map(e => [e.phase, e.inventory.cobblestone]), [
      ['start', 0], ['finish', 7], ['observe', 7], ['before_action', 8], ['after_action', 9],
    ]);
    assert.ok(samples.every(e => e.action_id === action.json.action_id));
    assert.equal(samples[2].nearby[0].id, 3);
    const views = await events(w, 'pickup_view');
    assert.equal(views.length, 1);
    assert.match(views[0].surroundings, /cobblestone ×1/);
    assert.equal((await events(w, 'pickup_drop'))[0].entity, 3);
    assert.equal(samples[3].next, '!goToCoordinates');
    assert.equal(samples[4].next_id, next.json.action_id);
    assert.deepEqual(samples[4].position, [14, 64, -5]);
    assert.deepEqual((await events(w, 'pickup_notice')).map(e => [e.entity, e.during]),
      [[2, null], [3, null], [4, next.json.action_id]]);
    await w.call('POST', '/leave');
    assert.equal(b.listenerCount('playerCollect'), 0);
    assert.equal(b.listenerCount('itemDrop'), 0);
    assert.equal(b.listenerCount('entityGone'), 0);
    assert.equal(b.listenerCount('diggingCompleted'), 0);
    assert.equal(b.listenerCount('blockUpdate'), 0);
    assert.equal(b.listenerCount('goal_updated'), 0);
    assert.equal(b.listenerCount('goal_reached'), 0);
  } finally { w.close(); }
});

test('break feedback distinguishes an observed drop from digging another block', async () => {
  const output = 'Broke stone at x:3.0, y:66.0, z:0.0.';
  const sync = [{ appeared: 1, item: 'cobblestone' }, { appeared: 0, timeout: 1 }];
  const w = await setup({ run: async () => ({ ok: true, note: { output, break_drop_sync: sync.shift() } }) });
  try {
    await w.join();
    for (let i = 0; i < 2; i++)
      await w.call('POST', '/act', { action: 'breakBlockAt', args: [3, 66, 0], wait_ms: 1000 });
    const [drop, timeout] = await events(w, 'action_done');
    assert.equal(drop.output, output);
    assert.ok(drop.summary.includes(output));
    assert.match(drop.summary, /cobblestone の落下物.*移動.*collectBlocks/);
    assert.equal(timeout.summary, undefined);
  } finally { await w.close(); }
});

test('distant break waits for a matching drop without moving or waiting on the approach', async () => {
  const command = { breakAt: [0, 62, 1], token: new AbortController() };
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 64, 0.5) },
    collectBlock: { targets: { empty: true } },
    registry: { blocksByName: { stone: { drops: [1] } }, items: { 1: { name: 'cobblestone' } } },
    dig: async () => 42,
  });
  syncDirectDig(bot, () => command, 30);
  const stone = { name: 'stone', position: new Vec3(0, 62, 1) };
  await bot.dig({ ...stone, position: new Vec3(0, 62, 2) });
  bot.entity.position.y = 62;
  await bot.dig(stone);
  assert.equal(command.dropSync, undefined);
  bot.entity.position.y = 64;
  const pending = bot.dig(stone);
  bot.emit('itemDrop', { position: new Vec3(0.5, 62.5, 1.5), getDroppedItem: () => ({ name: 'cobblestone' }) });
  assert.equal(await pending, 42);
  assert.equal(command.dropSync.appeared, 1);
  assert.equal(command.dropSync.item, 'cobblestone');
  assert.equal(command.removalDrop.getDroppedItem().name, 'cobblestone');
  assert.equal(command.directDrop, undefined);
  assert.equal(bot.listenerCount('itemDrop'), 0);
});

test('direct digs synchronize only matching drops and release listeners on every exit', async () => {
  const controller = new AbortController();
  const command = { collection: ['iron_ore', 3], token: controller };
  const bot = Object.assign(new EventEmitter(), {
    collectBlock: { targets: { empty: true } },
    registry: { blocksByName: { iron_ore: { drops: [1] } }, items: { 1: { name: 'raw_iron' } } },
    dig: async block => { if (block.error) throw Error('interrupted'); return 42; },
  });
  syncDirectDig(bot, () => command, 30);
  const block = { name: 'iron_ore', position: new Vec3(12, 63, -16) };
  const drop = (name, x) => bot.emit('itemDrop', { position: new Vec3(x, 63.5, -15.5),
    getDroppedItem: () => ({ name }) });
  const first = bot.dig(block);
  drop('dirt', 12.5);
  drop('raw_iron', 20);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(command.dropSync, undefined);
  drop('raw_iron', 12.5);
  assert.equal(await first, 42);
  assert.equal(command.dropSync.appeared, 1);
  await bot.dig(block);
  assert.equal(command.dropSync.timeout, 1);
  await assert.rejects(bot.dig({ ...block, error: true }), /interrupted/);
  const last = bot.dig(block);
  controller.abort();
  await last;
  assert.equal(command.dropSync.cancelled, 1);
  assert.equal(bot.listenerCount('itemDrop'), 0);
  assert.equal(bot.listenerCount('end'), 0);
  bot.collectBlock.targets.empty = false;
  await bot.dig(block);
  assert.equal(command.dropSync.cancelled, 1);
});

test('only the direct drop on a clear level landing gets a closer approach once', async () => {
  const command = { collection: ['oak_log', 3], token: new AbortController() };
  const block = { name: 'oak_log', position: new Vec3(3, 74, 0) };
  const drop = { position: new Vec3(3.4, 74.3, 0.4), getDroppedItem: () => ({ name: 'oak_log' }) };
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 74, 0.5) },
    collectBlock: { targets: { empty: true } },
    registry: { blocksByName: { oak_log: { drops: [1] } }, items: { 1: { name: 'oak_log' } } },
    dig: async () => { bot.emit('itemDrop', drop); },
    pathfinder: { goto: async goal => goal.rangeSq },
    blockAt: p => p.y === 73 ? { boundingBox: 'block' } : { name: 'air' },
  });
  syncDirectDig(bot, () => command);
  const follow = entity => bot.pathfinder.goto(new pf.goals.GoalFollow(entity, 1));
  await bot.dig(block);
  assert.equal(await follow({ ...drop }), 1);
  assert.equal(await follow(drop), 0);
  assert.equal(await follow(drop), 1);
  await bot.dig(block);
  bot.entity.position.y++;
  assert.equal(await follow(drop), 1);
  bot.entity.position.y--;
  await bot.dig(block);
  bot.blockAt = () => ({ name: 'air' });
  assert.equal(await follow(drop), 1);
  assert.equal(command.dropSync.closer, 1);
});

test('only leave a straight open shaft when coordinates are allowed and the rim is clear', () => {
  const surface = { action: 'goToSurface', args: [] };
  assert.equal(commandText(surface, allowedCommands([])).checkShaft, true);
  assert.equal(commandText(surface, allowedCommands(['!goToCoordinates'])).checkShaft, false);
  const feet = new Vec3(-5.45, 61, -12.5);
  const air = { name: 'air', boundingBox: 'empty' };
  const solid = { name: 'stone', boundingBox: 'block' };
  let obstacle;
  const bot = { entity: { position: feet }, game: { minY: -64, height: 384 },
    blockAt(p) {
      if (p.equals(obstacle ?? feet)) return solid;
      return p.y >= 64 || (p.x === -6 && p.z === -13) ? air : solid;
    } };
  assert.deepEqual(shaftExit(bot), new Vec3(-5, 64, -13));
  for (obstacle of [new Vec3(-6, 82, -13), new Vec3(-5, 65, -13)]) {
    assert.equal(shaftExit(bot), null);
  }
  bot.blockAt = () => null;
  assert.equal(shaftExit(bot), null);
  bot.blockAt = () => air;
  assert.equal(shaftExit(bot), null);
});

test('only limit vertical digging when bedrock occurs within the requested loaded column', () => {
  const cmd = commandText({ action: 'digDown', args: [30] }, allowedCommands([]));
  assert.equal(cmd.digDown, 30);
  let obstacle = 'stone';
  const bot = { game: { minY: 60 }, entity: { position: new Vec3(0.5, 64.5, 0.5) },
    blockAt(p) {
      assert.ok(p.y >= 60);
      if (p.y === 62 && !obstacle) return null;
      return { name: p.y === 60 ? 'bedrock' : obstacle };
    } };
  assert.equal(depthBeforeBedrock(bot, 3), null);
  assert.equal(depthBeforeBedrock(bot, 4), 3);
  for (obstacle of ['water', 'lava', null])
    assert.equal(depthBeforeBedrock(bot, cmd.digDown), null);
  obstacle = 'stone';
  bot.game.minY = 61;
  assert.equal(depthBeforeBedrock(bot, Number.MAX_SAFE_INTEGER), null);
});

test('successful smelting waits only for the reported gain and releases listeners', async () => {
  const bot = new EventEmitter();
  const inv = bot.inventory = new EventEmitter();
  let count = 2;
  inv.items = () => [{ name: 'iron_ingot', count }];
  const signal = new AbortController().signal;
  const success = 'Action output:\nSuccessfully smelted raw_iron, got 3 iron_ingot.\n';
  const wait = (output = success, ms = 500) => awaitSmeltOutput(bot, { iron_ingot: 2 },
    ['raw_iron', 3], output, signal, ms);
  for (const output of ['', success + success, success.replace('3', '2'), success.replace('raw_iron', 'raw_gold')])
    assert.equal(wait(output), undefined);
  const pending = wait();
  count = 4;
  inv.emit('updateSlot');
  assert.equal(inv.listenerCount('updateSlot'), 1);
  count = 5;
  inv.emit('updateSlot');
  const result = await pending;
  assert.equal(result.reason, 'updated');
  assert.equal(result.target, 5);
  assert.equal(wait(), undefined);
  count = 2;
  const disconnected = wait();
  bot.emit('end');
  assert.equal((await disconnected).reason, 'cancelled');
  assert.equal((await wait(success, 5)).reason, 'timeout');
  assert.equal(inv.listenerCount('updateSlot'), 0);
  assert.equal(bot.listenerCount('end'), 0);
});

test('only useOn aimed at a loose item requires contact', () => {
  const parse = target => commandText({ action: 'useOn', args: ['hand', target] }, allowedCommands([]));
  for (const target of ['item', 'ITEM', 'dropped_item']) assert.equal(parse(target).useOnDrop, true);
  for (const target of ['item_frame', 'cow', 'lever', 'nothing']) assert.equal(parse(target).useOnDrop, false);
});

test('arrival synchronizes only a nearby item at the chosen coordinates', async () => {
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 64, 0.5) },
    entities: { 7: { name: 'item', position: new Vec3(0.5, 62, 1.5),
      getDroppedItem: () => ({ name: 'cobblestone', count: 1 }) } },
    inventory: new EventEmitter(),
  });
  const cmd = commandText({ action: 'goToCoordinates', args: [0.5, 62, 1.5, 1] }, allowedCommands([]));
  assert.deepEqual(cmd.destination, [0.5, 62, 1.5]);
  const controller = new AbortController();
  const wait = (target = cmd.destination) => awaitArrivalPickup(bot, {}, target, controller.signal);
  bot.inventory.items = () => [];
  assert.equal(wait(), undefined);
  bot.entity.position = new Vec3(0.5, 62.9, 1.5);
  assert.equal(wait([0.5, 62, 2.5]), undefined);
  const pending = wait();
  bot.inventory.items = () => [{ name: 'cobblestone', count: 1 }];
  bot.inventory.emit('updateSlot');
  assert.equal((await pending).reason, 'updated');
  assert.equal(wait(), undefined);
  assert.equal(bot.inventory.listenerCount('updateSlot'), 0);
});

test('arrival observes one falling drop across stale spawn and landing coordinates', async () => {
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 64, 3.5), onGround: true },
    entities: {}, inventory: new EventEmitter(),
  });
  const controller = new AbortController();
  const target = [0.32, 66.54, 3.6];
  const wait = (dest = target) => awaitArrivalPickup(bot, {}, dest, controller.signal);
  bot.inventory.items = () => [];
  assert.equal(wait(), undefined);
  const item = { name: 'item', position: new Vec3(0.88, 64, 4.7),
    getDroppedItem: () => ({ name: 'stone_bricks', count: 1 }) };
  bot.entities = { 17: item, 18: { ...item } };
  assert.equal(wait(), undefined);
  delete bot.entities[18];
  assert.equal(wait([1.32, 66.54, 3.6]), undefined);
  assert.equal(wait([0, 64, 3]), undefined);
  const pending = wait();
  bot.inventory.items = () => [{ name: 'stone_bricks', count: 1 }];
  bot.inventory.emit('updateSlot');
  assert.equal((await pending).reason, 'updated');
  assert.equal(wait(), undefined);
  bot.inventory.items = () => [];
  item.position = new Vec3(3.29, 66.37, 0.37);
  bot.entity.position = new Vec3(1.31, 64, 0.5);
  assert.equal(wait([3, 64, 0]), undefined);
  bot.entity.position.x = 2.41;
  const falling = wait([3, 64, 0]);
  controller.abort();
  assert.equal((await falling).reason, 'cancelled');
  assert.equal(bot.inventory.listenerCount('updateSlot'), 0);
});

test('arrival during descent can observe pickup below the feet before the next decision', async () => {
  const target = new Vec3(0.13, 62, 0.88);
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 63.92, 0.5), velocity: new Vec3(0, -0.1, 0), onGround: true },
    entities: { 5: { name: 'item', position: target, getDroppedItem: () => ({ name: 'cobblestone', count: 1 }) } },
    inventory: new EventEmitter(),
  });
  bot.inventory.items = () => [];
  const controller = new AbortController();
  const wait = () => awaitArrivalPickup(bot, {}, [0.13, 62, 0.88], controller.signal);
  assert.equal(wait(), undefined);
  bot.entity.onGround = false;
  bot.entity.velocity.y = 0.1;
  assert.equal(wait(), undefined);
  bot.entity.velocity.y = -0.1;
  bot.entity.position.x = 2;
  assert.equal(wait(), undefined);
  bot.entity.position.x = 0.5;
  bot.entity.position.y = 65;
  assert.equal(wait(), undefined);
  bot.entity.position.y = 63.92;
  const pending = wait();
  bot.inventory.items = () => [{ name: 'cobblestone', count: 1 }];
  bot.inventory.emit('updateSlot');
  assert.equal((await pending).reason, 'updated');
  assert.equal(bot.inventory.listenerCount('updateSlot'), 0);
});

test('direct break waits for a nearby matching inventory gain only', async () => {
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(-0.5, 62, 0.5) },
    registry: { blocksByName: { stone: { drops: [1] } }, items: { 1: { name: 'cobblestone' } } },
    inventory: new EventEmitter(),
  });
  let count = 2;
  bot.inventory.items = () => [{ name: 'cobblestone', count }];
  const controller = new AbortController();
  const output = 'Action output:\nBroke stone at x:-1.0, y:62.0, z:1.0.\n';
  const wait = (text = output, target = [-1, 62, 1], ms = 500) =>
    awaitBreakPickup(bot, { cobblestone: 2 }, target, text, controller.signal, ms);
  assert.equal(wait('Skipping block'), undefined);
  assert.equal(wait(output, [0, 62, 1]), undefined);
  assert.equal(wait(output + output), undefined);
  bot.entity.position.y = 64;
  assert.equal(wait(), undefined);
  bot.entity.position.y = 62;
  assert.equal((await wait(output, undefined, 5)).reason, 'timeout');
  const pending = wait();
  count++;
  bot.inventory.emit('updateSlot');
  assert.equal((await pending).reason, 'updated');
  assert.equal(wait(), undefined);
  assert.equal(bot.inventory.listenerCount('updateSlot'), 0);
});

test('last pickup follows inventory changes, handles cancellation and never credits a timeout', async () => {
  const bot = new EventEmitter();
  const inv = bot.inventory = new EventEmitter();
  bot.registry = { blocksByName: { gold_ore: { drops: [1] } }, items: { 1: { name: 'raw_gold' } } };
  let amount = 3;
  inv.items = () => [{ name: 'raw_gold', count: amount }];
  const controller = new AbortController();
  const wait = (reported, limit = 500) => awaitLastPickup(bot, { raw_gold: 2 },
    { block: 'gold_ore', reported }, controller.signal, limit);
  assert.equal(wait(null), undefined);
  assert.equal(wait(1), undefined);
  assert.equal(wait(3), undefined);
  const pending = wait(2);
  inv.emit('updateSlot');
  assert.equal(inv.listenerCount('updateSlot'), 1);
  amount++;
  inv.emit('updateSlot');
  assert.equal((await pending).reason, 'updated');
  assert.equal((await wait(3, 5)).reason, 'timeout');
  const cancelled = wait(3);
  controller.abort();
  assert.equal((await cancelled).reason, 'cancelled');
  assert.equal(inv.listenerCount('updateSlot'), 0);
  assert.equal(bot.listenerCount('end'), 0);
});

test('collection distinguishes tool failures, depleted blocks and incomplete evidence', () => {
  const report = text => collectionReport(['gold_ore', 3], text);
  assert.deepEqual(report("Action output:\nDon't have right tools to harvest gold_ore. It needs a iron_pickaxe or better."), {
    block: 'gold_ore', requested: 3, reported: null, status: 'blocked', reason: 'missing_tool', tool: 'iron_pickaxe'
  });
  assert.deepEqual(report('No more gold_ore nearby to collect.\nCollected 1 gold_ore.'), {
    block: 'gold_ore', requested: 3, reported: 1, status: 'partial', reason: 'no_nearby_block'
  });
  assert.equal(report('Collected 0 gold_ore.').status, 'none');
  assert.equal(report('Collected 3 gold_ore.').status, 'complete');
  for (const text of ['Collected 4 gold_ore.', 'Collected 3 iron_ore.', 'Collected 1 gold_ore.\nCollected 2 gold_ore.', '', null]) {
    assert.equal(report(text).status, 'unknown');
  }
  assert.equal(inventoryDelta(null, {}), null);
  assert.deepEqual(inventoryDelta({ torch: 1, raw_gold: 1 }, { raw_gold: 3 }), { torch: -1, raw_gold: 2 });
});

test('recipe runs are distinct from item counts and unrelated or conflicting logs', () => {
  const report = output => craftReport(['stick', 3], output);
  const partial = 'Not enough oak_planks to craft 3, crafted 2. You now have 8 stick.';
  const success = 'Successfully crafted stick, you now have 12 stick.';
  assert.equal(report(success).reported, 3);
  assert.deepEqual(report(partial), { item: 'stick', requested: 3, reported: 2,
    status: 'partial', reason: 'missing_materials', limiting: 'oak_planks' });
  assert.equal(report('Crafting stick requires a crafting table.').reason, 'missing_table');
  assert.equal(report('stick is either not an item, or it does not have a crafting recipe!').reason, 'no_recipe');
  for (const text of [null, '', success + '\n' + partial, partial.replace('2.', '4.'), success.replaceAll('stick', 'torch')])
    assert.equal(report(text).status, 'unknown');
});

test('missing ingredient batches use one available recipe and distinguish runs from output', () => {
  const recipes = name => ({
    wooden_axe: [[{ oak_planks: 3, stick: 2 }, { craftedCount: 1 }], [{ birch_planks: 3, stick: 2 }, { craftedCount: 1 }]],
    oak_planks: [[{ oak_log: 1 }, { craftedCount: 4 }]],
    stick: [[{ bamboo: 2 }, { craftedCount: 1 }], [{ oak_planks: 2 }, { craftedCount: 4 }]]
  })[name];
  const craft = { item: 'wooden_axe', requested: 2, reported: 0, status: 'blocked', reason: 'missing_materials' };
  const { batches } = materialEvidence(craft, { oak_planks: 8, stick: 2 }, recipes);
  const birch = materialEvidence(craft, { birch_planks: 8 }, recipes);
  assert.deepEqual(birch.materials, [
    { item: 'birch_planks', required: 6, held: 8, missing: 0 },
    { item: 'stick', required: 4, held: 0, missing: 4 },
  ]);
  assert.match(craftSummary({ craft: { ...craft, ...birch } }), /stick 必要4個・所持0個・不足4個/);
  assert.deepEqual(batches, [{ item: 'stick', inputs: { oak_planks: 2 }, output: 4 }]);
  assert.match(craftSummary({ craft: { ...craft, batches } }), /1回分の例：oak_planks 2個 → stick 4個/);
  for (const inventory of [null, {}, { bamboo: 2 }, { oak_planks: 8, stick: 4 }])
    assert.equal(materialEvidence(craft, inventory, recipes).batches, undefined);
  for (const other of [{ status: 'partial' }, { reason: 'missing_table' }, { item: 'unknown' }])
    assert.deepEqual(materialEvidence({ ...craft, ...other }, { oak_planks: 8 }, recipes), {});
});

test('blocked craft retains its evidence for a direct request, replay and skill', async () => {
  const w = await setup({ run: async c => {
    const output = 'You do not have the resources to craft a wooden_axe. It requires: oak_planks: 3, stick: 2.';
    const craft = craftReport(c.craft, output);
    craft.materials = [{ item: 'birch_planks', required: 3, held: 8, missing: 0 },
                       { item: 'stick', required: 2, held: 0, missing: 2 }];
    return { ok: true, note: { output, craft, changed: {} } };
  }});
  try {
    await w.join();
    const request = { action: 'craftRecipe', args: ['wooden_axe', 1], wait_ms: 2000 };
    const { json } = await w.call('POST', '/act', request);
    assert.equal(json.result.ok, true);
    assert.equal(json.result.craft.reason, 'missing_materials');
    const [event] = await events(w, 'action_done');
    assert.match(event.summary, /製作報告 0\/1回、材料不足。.*birch_planks 必要3個.*持ち物の増減：なし/);
    assert.doesNotMatch(event.summary, /oak_planks/);
    assert.match(event.output, /oak_planks/);
    const replay = await w.call('POST', '/act', { ...request, reuse_action_id: json.action_id });
    assert.equal(replay.json.reused, true);
    assert.deepEqual(replay.json.result.craft, event.craft);
    const content = 'async function main() { return await act("craftRecipe", "wooden_axe", 1); }';
    await w.call('PUT', '/workspace/game/skills/axe.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'axe' });
    const [done] = await events(w, 'skill_done');
    assert.deepEqual(done.result.craft, event.craft);
    assert.deepEqual(done.trail[0].craft, event.craft);
    assert.match(done.result.output, /oak_planks/);
    assert.match(done.trail[0].output, /birch_planks/);
    assert.doesNotMatch(done.trail[0].output, /oak_planks/);
  } finally { w.close(); }
});

test('skill trail drops only a redundant confirmed placement echo', () => {
  const args = ['stone_bricks', 3, 65, -2];
  const placement = { item: args[0], target: args.slice(1), status: 'placed', before: 'air', after: args[0] };
  const output = 'Action output:\nPlaced stone_bricks at (3, 65, -2).\n';
  const result = { ok: true, placement, output };
  assert.equal(placementTrail('placeBlockAt', args, result), '設置確認（air → stone_bricks）');
  assert.equal(result.output, output);
  assert.equal(placementSummary(placement), 'stone_bricks (3, 65, -2) 設置確認（air → stone_bricks）');
  for (const [action, inputs, out] of [
    ['placeHere', [args[0]], result],
    ['placeBlockAt', ['glass', ...placement.target], result],
    ['placeBlockAt', [args[0], 3, 65, 2], result],
    ['placeBlockAt', args, { ...result, ok: false }],
    ['placeBlockAt', args, { ...result, output: output + 'Warning' }],
    ['placeBlockAt', args, { ...result, placement: { ...placement, status: 'not_placed', after: 'air' } }],
  ]) {
    assert.equal(placementTrail(action, inputs, out), placementSummary(out.placement) + ' ' + out.output);
  }
});

test('missing supplies require a matching placement diagnostic and an unchanged cell', () => {
  const bot = { blockAt: () => ({ name: 'air' }) };
  const start = { target: [1, 65, 0], item: 'oak_stairs', before: 'air' };
  const out = "Action output:\r\nDon't have any oak_stairs to place.\r\n";
  const miss = placementReport(bot, start, out);
  assert.equal(miss.reason, 'missing_item');
  assert.match(placementSummary(miss), /手持ちに oak_stairs/);
  assert.match(reviewPlacements([miss]).observation_note, /手持ちに oak_stairs/);
  assert.equal(placementReport(bot, start, out.replace('oak_stairs', 'glass')).reason, undefined);
  assert.equal(placementReport(bot, start, out.replace("Don't", "Example: Don't")).reason, undefined);
  assert.equal(placementReport(bot, { ...start, item: 'water' },
    out.replace('oak_stairs', 'water_bucket')).required_item, 'water_bucket');
  assert.equal(placementReport(null, start, out).reason, undefined);
  bot.blockAt = () => ({ name: 'oak_stairs' });
  assert.equal(placementReport(bot, start, out).reason, undefined);
});

test('placement review keeps unresolved targets by item and cell, including unknown results', () => {
  const miss = { item: 'stone_bricks', target: [3, 66, 0], status: 'not_placed', reason: 'no_support' };
  assert.deepEqual(reviewPlacements([]), {});
  for (const status of ['placed', 'already_present']) {
    const fixed = reviewPlacements([miss, miss, { ...miss, status }]);
    assert.equal(fixed.placement_review.resolved, 1);
    assert.equal(fixed.placement_review.missing, 0);
    assert.equal(fixed.observation_note, undefined);
  }
  const other = { ...miss, item: 'dirt', status: 'placed' };
  const unknown = { ...miss, target: null, status: 'unknown' };
  const review = reviewPlacements([miss, other, unknown, unknown, { ...miss, target: [3, 66, 1], status: 'placed' }]);
  assert.equal(review.placement_review.missing, 1);
  assert.equal(review.placement_review.unknown, 2);
  assert.match(review.observation_note, /未設置1件、未確認2件/);
  const many = reviewPlacements(Array.from({ length: 20 }, (_, i) => ({ ...miss, target: [i, 66, 0] })));
  assert.equal(many.placement_review.pending.length, 6);
  assert.match(many.observation_note, /ほか14件/);
});

test('script return and an early missed placement both survive a full trail', async () => {
  const w = await setup({ run: async c => {
    const [item, ...target] = c.placement;
    const status = target[0] === 0 ? 'not_placed' : 'placed';
    return { ok: true, note: { placement: { item, target, status } } };
  } });
  try {
    await w.join();
    const content = 'async function main() { for(let i=0;i<14;i++) await act("placeBlockAt","stone_bricks",i,65,2); return "done"; }';
    await w.call('PUT', '/workspace/game/skills/build.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'build' });
    const [done] = await events(w, 'skill_done');
    assert.equal(done.result, 'done');
    assert.equal(done.ok, true);
    assert.equal(done.trail.length, 12);
    assert.equal(done.placement_review.attempts, 14);
    assert.deepEqual(done.placement_review.pending[0].target, [0, 65, 2]);
    assert.match(done.observation_note, /未設置1件/);
  } finally { w.close(); }
});

test('placement evidence uses the same target even if the player moves, and requires observations', () => {
  let block = 'air';
  const bot = { entity: { position: new Vec3(-0.3, 64.4, 3.2) },
    blockAt: p => { assert.deepEqual(p, new Vec3(-1, 64, 3)); return block && { name: block }; } };
  const start = beginPlacement(bot, ['stone_bricks']);
  assert.deepEqual(start, { item: 'stone_bricks', target: [-1, 64, 3], before: 'air' });
  bot.entity.position = new Vec3(3, 65, 2);
  block = 'stone_bricks';
  assert.equal(placementReport(bot, start, 'Failed to place').status, 'placed');
  const existing = beginPlacement(bot, ['stone_bricks', -1, 64, 3]);
  assert.equal(placementReport(bot, existing).status, 'already_present');
  block = null;
  assert.equal(placementReport(bot, start, 'Placed stone_bricks').status, 'unknown');
  const missing = beginPlacement(bot, ['stone_bricks', -1, 64, 3]);
  block = 'stone_bricks';
  assert.equal(placementReport(bot, missing).status, 'unknown');
  assert.equal(placementReport(null, start).status, 'unknown');
  block = 'wall_torch';
  assert.equal(placementReport(bot, { ...start, item: 'torch' }).status, 'unknown');
});

test('skills only shorten ordered exact success echoes and keep raw logs', () => {
  const trail = [1, 2].map(z => ({ action: 'placeBlockAt', args: ['stone_bricks', 3, 65, z],
    ok: true, output: '設置確認（air → stone_bricks）',
    placement: { item: 'stone_bricks', target: [3, 65, z], before: 'air', after: 'stone_bricks', status: 'placed' } }));
  const logs = [1, 2].map(z => `step ${z}: Action output:\nPlaced stone_bricks at (3, 65, ${z}).\n`);
  const out = { ok: true, acts: 2, logs };
  assert.deepEqual(placementLogView(out, trail), { log_view: ['step 1', 'step 2'] });
  for (const change of [{ ok: false }, { acts: 3 }, { logs: logs.slice().reverse() },
    { logs: [logs[0], logs[1] + 'warning'] }, { logs: [logs[0], 'different'] }])
    assert.deepEqual(placementLogView({ ...out, ...change }, trail), {});
  assert.deepEqual(placementLogView(out, [{ ...trail[0], output: 'warning' }, trail[1]]), {});
  assert.match(logs[0], /Action output/);
});

test('verified placement keeps raw script and action results alongside the short trail', async () => {
  const output = 'Action output:\nPlaced stone_bricks at (3, 65, 2).\n';
  const placement = { item: 'stone_bricks', target: [3, 65, 2], before: 'air', after: 'stone_bricks', status: 'placed' };
  const changed = { stone_bricks: -1 };
  let count = 2;
  const w = await setup({
    observe: () => ({ inventory: { stone_bricks: count } }),
    run: async () => {
      count--;
      return { ok: true, note: { placement, output } };
    },
  });
  try {
    await w.join();
    const content = 'async function main() { const r = await act("placeBlockAt", "stone_bricks", 3, 65, 2); log("wall: " + r.output); return r; }';
    await w.call('PUT', '/workspace/game/skills/build.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'build' });
    const [done] = await events(w, 'skill_done');
    const [event] = await events(w, 'action_done');
    assert.equal(event.output, output);
    assert.equal(done.result.output, output);
    assert.deepEqual(done.logs, ['wall: ' + output]);
    assert.deepEqual(done.log_view, ['wall']);
    assert.deepEqual(done.trail, [{ action: 'placeBlockAt', args: ['stone_bricks', 3, 65, 2],
      ok: true, output: '設置確認（air → stone_bricks）', placement, changed }]);
  } finally { w.close(); }
});

test('direct placement and a scripted placeHere distinguish support failure from command completion', async () => {
  const output = 'Action output:\nCannot place stone_bricks at (3, 65, 2): nothing to place on.';
  const w = await setup({ run: async c => {
    const bot = { entity: { position: new Vec3(3, 65, 2) }, blockAt: () => ({ name: 'air' }) };
    const start = beginPlacement(bot, c.placement);
    return { ok: true, note: { placement: placementReport(bot, start, output), output } };
  } });
  try {
    await w.join();
    const { json } = await w.call('POST', '/act', { action: 'placeBlockAt', args: ['stone_bricks', 3, 65, 2], wait_ms: 2000 });
    const [event] = await events(w, 'action_done');
    assert.equal(json.result.ok, true);
    assert.deepEqual(event.placement, { item: 'stone_bricks', target: [3, 65, 2], before: 'air', after: 'air',
      status: 'not_placed', reason: 'no_support' });
    assert.deepEqual(json.result.placement, event.placement);
    assert.match(event.summary, /未設置.*支え/);
    assert.equal(event.output, output);
    const content = 'async function main() { return await act("placeHere", "stone_bricks"); }';
    await w.call('PUT', '/workspace/game/skills/build.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'build' });
    const [done] = await events(w, 'skill_done');
    assert.deepEqual(done.result.placement, event.placement);
    assert.equal(done.placement_review.missing, 1);
    assert.match(done.observation_note, /未設置1件.*支え不足/);
    assert.deepEqual(done.trail[0].placement, event.placement);
    assert.match(done.trail[0].output, /未設置/);
    assert.equal(done.result.output, output);
  } finally { w.close(); }
});

test('command, events and skills keep pickup evidence separate from block count', async () => {
  const w = await setup({ run: async c => {
    const output = 'Action output:\nCollected 1 gold_ore.';
    return { ok: true, note: { output, collection: collectionReport(c.collection, output), changed: {} } };
  }});
  try {
    await w.join();
    const r = await w.call('POST', '/act', { command: '!collectBlocks("gold_ore", 1)', wait_ms: 2000 });
    assert.equal(r.json.result.ok, true);
    assert.equal(r.json.result.collection.status, 'complete');
    assert.deepEqual(r.json.result.changed, {});
    const [event] = await events(w, 'action_done');
    assert.match(event.summary, /採集報告 1\/1。持ち物の増減：なし/);
    const content = 'async function main() { return await act("collectBlocks", "gold_ore", 3); }';
    await w.call('PUT', '/workspace/game/skills/ore.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'ore' });
    const [done] = await events(w, 'skill_done');
    assert.equal(done.result.collection.status, 'partial');
    assert.deepEqual(done.trail[0].collection, done.result.collection);
  } finally { w.close(); }
});

test('twelve identical decisions during a long collection start one command with reuse', async () => {
  for (const reuse of [false, true]) {
    let starts = 0;
    const w = await setup({ run: c => new Promise(resolve => {
      starts++;
      c.token.signal.addEventListener('abort', () => resolve({ ok: false }));
    }) });
    try {
      await w.join();
      let id;
      for (let i = 0; i < 12; i++) {
        const r = await w.call('POST', '/act', { action: 'collectBlocks', args: ['oak_log', 8],
          reuse_action_id: reuse ? id : undefined });
        assert.equal(r.status, 202);
        assert.equal(Boolean(r.json.reused), reuse && i > 0);
        id = r.json.action_id;
      }
      assert.equal(starts, reuse ? 1 : 12);
      assert.equal((await w.call('POST', '/stop')).json.stopped, true);
      const results = await events(w, 'action_done');
      assert.equal(results.filter(e => e.reason === 'replaced').length, reuse ? 0 : 11);
      assert.equal(results.at(-1).reason, 'stopped');
    } finally { w.close(); }
  }
});

test('check the selected fuel only before deploying a portable furnace', () => {
  const command = commandText({ action: 'smeltItem', args: ['raw_iron', 3] }, allowedCommands([]));
  assert.deepEqual(command.smelt, ['raw_iron', 3]);
  const slots = [{ name: 'raw_iron', count: 3 }, { name: 'furnace', count: 1 }];
  const bot = { inventory: { slots, items: () => slots }, findBlocks: () => [] };
  const check = () => smeltShortage(bot, command.smelt);
  assert.match(check(), /no fuel/);
  slots.push({ name: 'oak_planks', count: 1 });
  assert.match(check(), /oak_planks.*need 2/);
  slots.push({ name: 'coal', count: 1 });
  assert.equal(check(), null);
  slots.pop();
  slots[2].count = 2;
  assert.equal(check(), null);
  slots[0].count = 2;
  assert.match(check(), /not have enough raw_iron/);
  slots[0].count = 3;
  slots.pop();
  bot.findBlocks = ({ maxDistance }) => {
    assert.equal(maxDistance, 16);
    return [new Vec3(2, 64, 0)];
  };
  bot.blockAt = () => ({ name: 'furnace' });
  assert.equal(check(), null);
  slots.pop();
  bot.findBlocks = () => { throw new Error('let the native base lookup run'); };
  assert.equal(check(), null);
});

test('production reselection covers a pending result without duplicating a craft or cancelling a smelt', async () => {
  const w = await setup({ run: c => c.craft ? Promise.resolve({ ok: true }) :
    new Promise(resolve => c.token.signal.addEventListener('abort', () => resolve({ ok: false }))) });
  try {
    await w.join();
    const craft = async (id, count = 1) => (await w.call('POST', '/act', { action: 'craftRecipe',
      args: ['diamond_pickaxe', count], reuse_action_id: id, wait_ms: 1000 })).json;
    const first = await craft();
    assert.equal(first.status, 'done');
    assert.deepEqual(await craft(first.action_id), { ...first, reused: true });
    assert.equal((await events(w, 'action_started')).length, 1);
    const changed = await craft(first.action_id, 2);
    const fresh = await craft();
    assert.equal(fresh.action_id, changed.action_id + 1);
    await w.call('POST', '/stop', {});
    assert.equal((await craft(fresh.action_id)).action_id, fresh.action_id + 1);
    const smelt = async id => (await w.call('POST', '/act', { action: 'smeltItem',
      args: ['raw_gold', 8], reuse_action_id: id })).json;
    const running = await smelt();
    assert.equal(running.status, 'running');
    assert.deepEqual(await smelt(running.action_id), { ...running, reused: true });
    await w.call('POST', '/stop', {});
  } finally { w.close(); }
});

test('collection reuse requires the exact live operation and never replaces stop or a fresh request', async () => {
  let finish;
  const w = await setup({ run: c => new Promise(resolve => {
    finish = () => resolve({ ok: true });
    c.token.signal.addEventListener('abort', () => resolve({ ok: false }));
  }) });
  try {
    assert.deepEqual((await w.join()).json.reusable_actions, ['collectBlocks', 'craftRecipe', 'smeltItem']);
    const collect = async (id, block = 'oak_log', count = 8) =>
      (await w.call('POST', '/act', { action: 'collectBlocks', args: [block, count], reuse_action_id: id })).json;
    const first = await collect();
    assert.deepEqual(await collect(first.action_id), { ...first, reused: true });
    assert.equal((await events(w, 'action_done')).length, 0);
    finish();
    await w.runner.current.done;
    const fresh = await collect(first.action_id);
    assert.equal(fresh.action_id, first.action_id + 1);
    const stale = await collect(first.action_id);
    const changed = await collect(stale.action_id, 'oak_log', 2);
    const other = await collect(changed.action_id, 'stone', 2);
    const explicit = await collect(undefined, 'stone', 2);
    assert.equal(explicit.action_id, fresh.action_id + 4);
    assert.equal((await w.call('POST', '/stop')).json.stopped, true);
    assert.deepEqual((await events(w, 'action_done')).map(e => e.reason ?? 'ok'),
      ['ok', 'replaced', 'replaced', 'replaced', 'replaced', 'stopped']);
  } finally { w.close(); }
});

test('a new action replaces the running one, and stop waits for the body to stop', async () => {
  const w = await setup({ run: c => new Promise(resolve => c.token.signal.addEventListener('abort', () => resolve({ ok: false }))) });
  try {
    await w.join();
    const a = await w.call('POST', '/act', { action: 'goToCoordinates', args: [0, 64, 0, 1] });
    assert.equal(a.json.status, 'running');
    const b = await w.call('POST', '/act', { command: '!goToCoordinates(5, 64, 5, 1)' });
    assert.equal(b.json.action_id, a.json.action_id + 1);
    const s = await w.call('POST', '/stop');
    assert.equal(s.json.stopped, true);
    const done = (await w.call('GET', '/events?after=0')).json.events.filter(e => e.kind === 'action_done');
    assert.deepEqual(done.map(e => [e.action_id, e.reason]), [[a.json.action_id, 'replaced'], [b.json.action_id, 'stopped']]);
  } finally { w.close(); }
});

test('actions are checked before they reach the body', () => {
  const allowed = allowedCommands([]);
  assert.equal(commandText({ action: 'newAction', args: ['x'] }, allowed).error, 'unknown_action');
  assert.equal(commandText({ action: 'stop' }, allowed).error, 'unknown_action');
  assert.equal(commandText({ action: 'stay', args: [-1] }, allowed).error, 'unknown_action');
  assert.equal(commandText({ action: 'collectBlocks', args: ['oak_log'] }, allowed).error, 'bad_args');
  assert.equal(commandText({ action: 'collectBlocks', args: ['oak"log', 1] }, allowed).error, 'bad_args');
  assert.equal(commandText({ action: 'collectBlocks', args: ['not_a_block', 1] }, allowed).error, 'bad_args');
  assert.equal(commandText({ action: 'inventory' }, allowed).query, true);
  assert.equal(commandText({ action: 'collectBlocks', args: ['oak_log', 1] }, allowedCommands(['!collectBlocks'])).error, 'unknown_action');
  const docs = worldDocs({ owner: 'Hakase', world: 'w1', version: '1.21.11' });
  assert.match(docs, /collectBlocks\(type: block, num: integer\)/);
  assert.match(docs, /goToCoordinates\(x: number, y: number, z: number, closeness: number\).*0は指定マス.*1は隣/);
  assert.match(docs, /placeHere\(type: block or item\).*操作開始時の足元.*切り下げ/);
  const limited = worldDocs({ blocked: ['!goToCoordinates', '!placeHere'] });
  assert.doesNotMatch(limited, /goToCoordinates\(|placeHere\(/);
  assert.doesNotMatch(docs, /newAction\(/);
});

test('events: later events only, long-poll wakes, dropped ranges are reported', async () => {
  const log = new EventLog({ max: 3 });
  const waiting = log.wait(0, 1000);
  log.push('a');
  assert.deepEqual((await waiting).events.map(e => e.kind), ['a']);
  for (const k of ['b', 'c', 'd']) log.push(k);
  const r = log.since(0);
  assert.deepEqual(r.events.map(e => e.kind), ['b', 'c', 'd']);
  assert.equal(r.dropped, true);
  assert.equal(log.since(4).events.length, 0);
  assert.equal(log.since(4).next, 4);
});

test('all check examples in the served docs parse as JSON and run', () => {
  const lines = worldDocs().split('\n');
  for (const name of Object.keys(PREDICATES)) {
    const line = lines.find(s => s.startsWith('- `' + name + '` '));
    const args = JSON.parse(line.split('`')[3]);
    assert.ok(PREDICATES[name].forms.some(fields =>
      Object.keys(fields).length === Object.keys(args).length &&
      Object.entries(fields).every(([key, type]) => type === 'integer' ? Number.isInteger(args[key]) : typeof args[key] === type)), name);
    const reply = check(fakeBot(), { predicate: name, args });
    assert.ok(reply.check_id, name);
  }
});

test('inventory checks follow the active player slots once the furnace window is ready', () => {
  const bot = fakeBot();
  const have = item => check(bot, { predicate: 'inventory_at_least', args: { item, count: 1 } });
  bot.currentWindow = { items: () => [{ name: 'glass', count: 3 }] };
  assert.equal(have('oak_log').observed.count, 8);
  bot.currentWindow.close = () => {};
  assert.equal(have('oak_log').result, false);
  assert.equal(have('glass').observed.count, 3);
  bot.currentWindow = null;
  assert.equal(have('oak_log').observed.count, 8);
});

test('checks read only the world, and say unknown when they cannot see', () => {
  const bot = fakeBot();
  assert.equal(check(bot, { predicate: 'inventory_at_least', args: { item: 'oak_log', count: 8 } }).result, true);
  assert.equal(check(bot, { predicate: 'inventory_at_least', args: { item: 'oak_log', count: 9 } }).result, false);
  assert.equal(check(bot, { predicate: 'near_player', args: { distance: 3 } }, { owner: 'Hakase' }).result, true);
  assert.equal(check(bot, { predicate: 'near_player', args: { player: 'Other', distance: 3 } }).result, 'unknown');
  assert.equal(check(bot, { predicate: 'block_at', args: { x: 10, y: 63, z: -5, name: 'grass_block' } }).result, true);
  assert.equal(check(bot, { predicate: 'block_at', args: { x: 0, y: 0, z: 0, name: 'stone' } }).result, 'unknown');
  assert.equal(check(bot, { predicate: 'nope' }).error, 'unknown_predicate');
  assert.equal(check(bot, { predicate: 'near_position', args: { x: 'a' } }).error, 'bad_args');
  assert.match(check(bot, { predicate: 'health_at_least', args: { value: 10 } }).check_id, /^[0-9a-f-]{36}$/);
});

test('different levels at one address share game skills but keep separate places', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'ciel-levels-'));
  try {
    const open = level => new Workspace({ root, game: 'minecraft',
      world: worldId(path.join(root, 'world-id', level), 'mc', 25565) });
    const valley = open('ciel-research-v1');
    const deep = open('ciel-deep-v1');
    assert.ok(valley.world && deep.world);
    assert.notEqual(valley.world, deep.world);
    await valley.write('game/skills/sample.js', 'async function main() {}', null);
    await valley.write('world/places.json', '{"home":[1,64,2]}', null);
    assert.equal((await deep.read('game/skills/sample.js')).content, 'async function main() {}');
    assert.equal((await deep.read('world/places.json')).content, null);
    assert.deepEqual((await deep.list()).files.map(f => f.path), ['game/skills/sample.js']);
    const returned = open('ciel-research-v1');
    assert.equal(returned.world, valley.world);
    assert.equal((await returned.read('world/places.json')).content, '{"home":[1,64,2]}');
  } finally { await fs.rm(root, { recursive: true, force: true }); }
});

test('workspace: game and world scopes, versions, appends and path limits', async () => {
  const w = await setup();
  try {
    await w.join();
    const created = await w.call('PUT', '/workspace/game/KNOWLEDGE.md', { content: '# 知識\n', base_version: null });
    assert.equal(created.status, 200);
    for (const name of ['worlds', 'WORLDS', 'Worlds.']) {
      const file = '/workspace/game/' + name + '/w2/places.json';
      assert.equal((await w.call('GET', file)).status, 400);
      assert.equal((await w.call('PUT', file, { content: '{}', base_version: null })).status, 400);
    }
    const again = await w.call('PUT', '/workspace/game/KNOWLEDGE.md', { content: 'x', base_version: null });
    assert.equal(again.status, 409);
    const read = await w.call('GET', '/workspace/game/KNOWLEDGE.md');
    assert.equal(read.json.content, '# 知識\n');
    assert.equal(read.json.version, created.json.version);
    assert.equal((await w.call('PUT', '/workspace/game/KNOWLEDGE.md', { content: 'y', base_version: read.json.version })).status, 200);
    assert.equal((await w.call('POST', '/workspace/world/EPISODES.jsonl', { records: [{ a: 1 }, { b: 2 }] })).json.appended, 2);
    assert.equal(await fs.readFile(path.join(w.root, 'minecraft', 'worlds', 'w1', 'EPISODES.jsonl'), 'utf8'), '{"a":1}\n{"b":2}\n');
    assert.equal((await w.call('PUT', '/workspace/game/skills/a.json', { content: '{bad', base_version: null })).json.error, 'bad_json');
    for (const bad of ['/workspace/game/../x.md', '/workspace/game/x.txt', '/workspace/other/x.md', '/workspace/game/a/b/c/d.md'])
      assert.equal((await w.call('PUT', bad, { content: 'x', base_version: null })).status, 400, bad);
    const list = await w.call('GET', '/workspace');
    assert.deepEqual(list.json.files.map(f => f.path).sort(), ['game/KNOWLEDGE.md', 'world/EPISODES.jsonl']);
  } finally { w.close(); }
});

const SKILL = `// when: 原木を集めて数を確かめる
// args: count
async function main(args) {
  const r = await act('collectBlocks', 'oak_log', args.count);
  log('集めた', r.output);
  const home = await place('拠点');
  return { ok: r.ok, home, enough: (await check('inventory_at_least', { item: 'oak_log', count: 8 })).result };
}
`;

async function events(w, kind) {
  for (let i = 0; i < 50; i++) {
    const found = (await w.call('GET', '/events?after=0')).json.events.filter(e => e.kind === kind);
    if (found.length) return found;
    await new Promise(r => setTimeout(r, 50));
  }
  return [];
}

test('skill revisions survive two edits, conflicts and restoration without becoming runnable names', async () => {
  const w = await setup();
  const url = '/workspace/game/skills/get_logs.js';
  const put = (content, base_version = null) => w.call('PUT', url, { content, base_version });
  try {
    await w.join();
    const a = (await put(SKILL)).json.version;
    assert.equal((await put('async function main( {', a)).json.error, 'bad_skill_code');
    assert.equal((await w.call('GET', url)).json.version, a);
    const code = 'async function main(args) { return 2; }';
    const edits = await Promise.all([put(code, a), put(code + ' ', a)]);
    assert.deepEqual(edits.map(r => r.status).sort(), [200, 409]);
    const b = edits.find(r => r.status === 200).json.version;
    const run = await w.call('POST', '/run', { skill: 'get_logs' });
    const c = (await put('async function main(args) { return 3; }', b)).json.version;
    assert.equal(run.json.version, b);
    assert.equal((await events(w, 'skill_started'))[0].version, b);
    assert.equal((await events(w, 'skill_done'))[0].version, b);
    assert.deepEqual((await w.call('GET', url + '?history=1')).json.archived, [a, b].sort());
    const previous = (await w.call('GET', url + '?version=' + a)).json;
    assert.equal(previous.content, SKILL);
    assert.equal((await put(previous.content, b)).status, 409);
    assert.equal((await put(previous.content, c)).json.version, a);
    assert.deepEqual((await w.call('GET', url + '?history=1')).json.archived, [b, c].sort());
    assert.equal((await w.call('GET', '/workspace')).json.files.length, 1);
    assert.equal((await w.call('GET', url + '?version=../x')).status, 400);
    assert.equal((await w.call('GET', url + '?version=' + '0'.repeat(64))).status, 404);
    assert.equal((await w.call('GET', '/workspace/game/skills/other.js?version=' + b)).status, 404);
    assert.equal((await w.call('PUT', url + '?version=' + a, { content: code, base_version: a })).status, 400);
    assert.equal((await w.call('GET', '/workspace/game/KNOWLEDGE.md?history=1')).status, 400);
  } finally { w.close(); }
});

test('archive errors preserve the active skill and corrupt history is not returned', async () => {
  const w = await setup();
  try {
    const ws = new Workspace({ root: w.root, game: 'minecraft', world: 'w1' });
    const rel = 'game/skills/test_skill.js';
    const a = await ws.write(rel, SKILL, null);
    const archive = path.join(w.root, 'minecraft', '.skill-history', 'test_skill.js');
    await fs.mkdir(path.dirname(archive));
    await fs.writeFile(archive, 'occupied');
    await assert.rejects(ws.write(rel, 'next', a.version));
    assert.equal((await ws.read(rel)).content, SKILL);
    await fs.rename(archive, archive + '.occupied');
    const b = await ws.write(rel, 'next', a.version);
    assert.ok(b.version);
    await fs.writeFile(path.join(archive, a.version), 'corrupt');
    assert.equal((await ws.skillHistory(rel, a.version)).error, 'corrupt_version');
  } finally { w.close(); }
});

test('skill completion records inventory snapshots even without actions', async () => {
  const inventory = { oak_planks: 6, stick: 4 };
  const w = await setup({ observe: () => ({ inventory }) });
  try {
    await w.join();
    const content = 'async function main(args) { return "skipped"; }';
    await w.call('PUT', '/workspace/game/skills/sample.js', { content });
    await w.call('POST', '/run', { skill: 'sample' });
    const [done] = await events(w, 'skill_done');
    assert.equal(done.acts, 0);
    assert.deepEqual(done.inventory_before, inventory);
    assert.deepEqual(done.inventory_after, inventory);
    inventory.stick = 7;
    assert.equal((await events(w, 'skill_done'))[0].inventory_after.stick, 4);
  } finally { w.close(); }
});

test('a skill script is checked when written and runs actions through the same checks', async () => {
  const w = await setup();
  try {
    await w.join();
    const bad = await w.call('PUT', '/workspace/game/skills/get_logs.js', { content: 'async function main( {', base_version: null });
    assert.equal(bad.status, 400);
    assert.equal(bad.json.error, 'bad_skill_code');
    assert.equal((await w.call('PUT', '/workspace/game/other.js', { content: SKILL, base_version: null })).status, 400);
    assert.equal((await w.call('PUT', '/workspace/game/skills/get_logs.js', { content: SKILL, base_version: null })).status, 200);
    await w.call('PUT', '/workspace/world/places.json', { content: JSON.stringify({ 拠点: { x: 1, y: 64, z: 2 } }), base_version: null });
    const r = await w.call('POST', '/run', { skill: 'get_logs', args: { count: 4 } });
    assert.equal(r.status, 202);
    const [done] = await events(w, 'skill_done');
    assert.equal(done.ok, true);
    assert.deepEqual(done.result, { ok: true, home: { x: 1, y: 64, z: 2 }, enough: true });
    assert.deepEqual(done.logs, ['集めた ran !collectBlocks("oak_log", 4)']);
    assert.equal(done.acts, 1);
    assert.deepEqual(done.trail, [{ action: 'collectBlocks', args: [4], ok: true, output: 'ran !collectBlocks("oak_log", 4)', changed: {} }].map(t => ({ ...t, args: ['oak_log', 4] })));
    const acted = (await w.call('GET', '/events?after=0')).json.events.find(e => e.kind === 'action_done');
    assert.equal(acted.in_skill, r.json.run_id);
    assert.equal((await w.call('POST', '/run', { skill: 'no_such_skill' })).status, 404);
  } finally { w.close(); }
});

test('a failing skill reports its line, and stop ends a running skill', async () => {
  const w = await setup();
  try {
    await w.join();
    await w.call('PUT', '/workspace/game/skills/broken.js', { content: 'async function main() {\n  const x = 1;\n  missing();\n}', base_version: null });
    await w.call('POST', '/run', { skill: 'broken' });
    const [failed] = await events(w, 'skill_done');
    assert.equal(failed.ok, false);
    assert.equal(failed.line, 3);
    assert.equal(failed.error_kind, 'exception');
    await w.call('PUT', '/workspace/game/skills/forever.js', { content: 'async function main() {\n  while (true) await sleep(100);\n}', base_version: null });
    await w.call('POST', '/run', { skill: 'forever' });
    assert.equal((await w.call('GET', '/observe')).json.skill_running, 'forever');
    await w.call('POST', '/stop');
    const done = await events(w, 'skill_done');
    assert.equal(done.at(-1).skill, 'forever');
    assert.equal(done.at(-1).cancelled, true);
    assert.equal(done.at(-1).error_kind, undefined);
  } finally { w.close(); }
});

test('a rejected command or inventory check preserves a running skill until a valid replacement', async () => {
  const w = await setup();
  try {
    await w.join();
    const bot = fakeBot();
    bot.game = { gameMode: 'survival' };
    bot.inventory.slots = [];
    w.runner.agent = { bot, blocked_actions: [] };
    const content = 'async function main() { while (true) await sleep(100); }';
    await w.call('PUT', '/workspace/game/skills/active.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'active' });
    const running = async () => (await w.call('GET', '/observe')).json.skill_running;
    assert.equal(await running(), 'active');
    assert.equal((await w.call('POST', '/act', { action: 'collectBlocks', args: [] })).status, 400);
    assert.equal(await running(), 'active');
    const check = await w.call('POST', '/act', { action: 'inventory' });
    assert.match(check.json.output, /INVENTORY/);
    assert.equal(await running(), 'active');
    assert.equal((await w.call('POST', '/act', { action: 'collectBlocks', args: ['oak_log', 1] })).status, 202);
    assert.equal((await events(w, 'skill_done'))[0].cancelled, true);
  } finally { w.close(); }
});

test('same collection survives a rejected direct wait only in the single-wait session', async () => {
  for (const single of [false, true]) {
    const w = await setup({ run: c => new Promise(resolve =>
      c.token.signal.addEventListener('abort', () => resolve({ ok: false }))) });
    try {
      const joined = await w.call('POST', '/join', { exclude_direct: single ? ['wait'] : [] });
      w.setToken(joined.json.token);
      const collect = await w.call('POST', '/act', { action: 'collectBlocks', args: ['oak_log', 4] });
      assert.equal(collect.json.status, 'running');
      const wait = await w.call('POST', '/act', { command: '!wait(5)' });
      assert.equal(wait.status, single ? 400 : 202);
      assert.equal((await w.call('POST', '/stop')).json.stopped, true);
      const done = (await events(w, 'action_done')).find(e => e.action_id === collect.json.action_id);
      assert.equal(done.reason, single ? 'stopped' : 'replaced');
    } finally { w.close(); }
  }
});

test('direct exclusions keep wait available inside skills only', async () => {
  const w = await setup();
  try {
    assert.equal((await w.call('POST', '/join', { exclude_direct: 'wait' })).status, 400);
    const joined = await w.call('POST', '/join', { exclude_direct: ['wait'] });
    w.setToken(joined.json.token);
    assert.equal((await w.call('GET', '/actions')).json.actions.some(a => a.name === 'wait'), false);
    assert.equal((await w.call('POST', '/act', { action: 'wait', args: [1] })).status, 400);
    const content = 'async function main() { return (await act("wait", 1)).ok; }';
    await w.call('PUT', '/workspace/game/skills/pause.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'pause' });
    assert.equal((await events(w, 'skill_done'))[0].result, true);
  } finally { w.close(); }
});

test('a caller can leave actions out for its session, and skills cannot use them either', async () => {
  const w = await setup();
  try {
    const j = await w.call('POST', '/join', { exclude: ['obtainItem', 'chooseOption'] });
    w.setToken(j.json.token);
    const names = (await w.call('GET', '/actions')).json.actions.map(a => a.name);
    assert.ok(!names.includes('obtainItem') && names.includes('collectBlocks'));
    assert.ok(!(await w.call('GET', '/docs')).text.includes('`obtainItem` は'));
    assert.equal((await w.call('POST', '/act', { action: 'obtainItem', args: ['stick', 1] })).json.error, 'unknown_action');
    await w.call('PUT', '/workspace/game/skills/cheat.js', { content: "async function main() {\n  return await act('obtainItem', 'stick', 1);\n}", base_version: null });
    await w.call('POST', '/run', { skill: 'cheat' });
    const [done] = await events(w, 'skill_done');
    assert.equal(done.result.error, 'unknown_action');
    assert.equal((await w.call('POST', '/join', { exclude: ['bad name'] })).status, 400);
  } finally { w.close(); }
});

test('item quantities use the live recipe yield and round up once', () => {
  const bot = { registry: { itemsByName: { stick: { id: 3 } } },
    recipesFor: (_id, _meta, _n, table) => table ? [{ result: { count: 4 } }] : [] };
  const absent = () => null;
  for (const [quantity, runs] of [[1, 1], [3, 1], [4, 1], [5, 2]]) {
    const result = itemCraft(bot, ['stick', quantity], absent);
    assert.equal(result.text, `!craftRecipe("stick", ${runs})`);
    assert.equal(result.perRun, 4);
  }
  bot.recipesFor = () => [{ result: { count: 1 } }];
  assert.equal(itemCraft(bot, ['stick', 4], absent).craft[1], 4);
});

test('item mode scopes direct actions, query examples and reuse while skills retain runs', async () => {
  const received = [];
  const w = await setup({ run: async c => {
    received.push(c.craftItems ?? c.craft);
    return { ok: true, note: { output: 'done' } };
  }});
  try {
    w.runner.agent = { bot: { ...fakeBot(), inventory: { slots: [{ name: 'oak_planks', count: 4 }] },
      findBlocks: () => [] }, blocked_actions: [] };
    const joined = (await w.call('POST', '/join', { craft_items: true })).json;
    w.setToken(joined.token);
    assert.equal(joined.craft_items, true);
    assert.ok(joined.reusable_actions.includes('craftItems'));
    const names = (await w.call('GET', '/actions')).json.actions.map(a => a.name);
    assert.ok(names.includes('craftItems') && !names.includes('craftRecipe'));
    const query = await w.call('POST', '/act', { action: 'getCraftingPlan', args: ['stick', 4] });
    assert.match(query.json.output, /craftItems\("stick", 4\)/);
    for (const n of [0, -1, 0.5, '4', 3.25]) {
      assert.equal((await w.call('POST', '/act', { action: 'craftItems', args: ['stick', n] })).status, 400);
    }
    assert.equal((await w.call('POST', '/act', { command: '!craftRecipe("stick", 4)' })).status, 400);
    const request = { action: 'craftItems', args: ['stick', 4], wait_ms: 2000 };
    const r = (await w.call('POST', '/act', request)).json;
    assert.equal((await w.call('POST', '/act', { ...request, reuse_action_id: r.action_id })).json.reused, true);
    const content = 'async function main() { await act("craftItems", "stick", 3); return await act("craftRecipe", "stick", 1); }';
    await w.call('PUT', '/workspace/game/skills/sticks.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'sticks' });
    const [done] = await events(w, 'skill_done');
    assert.equal(done.result.ok, true);
    assert.deepEqual(received, [['stick', 4], ['stick', 3], ['stick', 1]]);
    assert.ok(!allowedCommands(['!craftRecipe'], true, true).some(c => c.name === '!craftItems'));
    assert.ok(!allowedCommands(['!craftItems'], true, true).some(c => c.name === '!craftItems'));
    assert.ok(allowedCommands(['!craftItems'], true, true).some(c => c.name === '!craftRecipe'));
    assert.ok(!allowedCommands(['!craftRecipe'], true).some(c => c.name === '!craftItems'));
  } finally { w.close(); }
});

test('recipe queries use actual planks, report recipe runs and never start an action', async () => {
  const w = await setup();
  try {
    const slots = [{ name: 'birch_planks', count: 8 }, { name: 'crafting_table', count: 1 }];
    w.runner.agent = { bot: { ...fakeBot(), inventory: { slots }, findBlocks: () => [] }, blocked_actions: [] };
    w.setToken((await w.call('POST', '/join', { exclude: ['obtainItem'] })).json.token);
    const query = async body => (await w.call('POST', '/act', body)).json.output;
    const text = await query({ action: 'getCraftingPlan', args: ['wooden_axe', 2] });
    assert.match(text, /craftRecipe\("stick", 1\).*birch_planks ×2 → stick ×4/);
    assert.match(text, /craftRecipe\("wooden_axe", 2\).*birch_planks ×6.*stick ×4/);
    assert.doesNotMatch(text, /oak_log|obtainItem/);
    assert.equal(slots[0].count, 8);
    slots.length = 0;
    const fallback = await query({ command: '!getCraftingPlan("wooden_axe", 2)' });
    assert.match(fallback, /oak_log/);
    assert.doesNotMatch(fallback, /obtainItem/);
    assert.equal(w.runner.current, null);
  } finally { w.close(); }
});

test('assisted sessions expose recipe plans without advertising or running excluded actions', async () => {
  const w = await setup();
  try {
    w.runner.agent = { bot: { ...fakeBot(), inventory: { slots: [] }, findBlocks: () => [] }, blocked_actions: [] };
    const exclude = ['obtainItem', 'buildHouse', 'buildStructure'];
    w.setToken((await w.call('POST', '/join', { exclude })).json.token);
    const plan = (await w.call('POST', '/act', { action: 'getCraftingPlan', args: ['stick', 4] })).json;
    assert.match(plan.output, /planks/);
    assert.doesNotMatch(plan.output, /obtainItem/);
    assert.deepEqual(w.runner.agent.blocked_actions, []);
    for (const action of exclude)
      assert.equal((await w.call('POST', '/act', { action })).json.error, 'unknown_action');
    const content = `async function main() {
      const plan = await act('getCraftingPlan', 'stick', 4);
      const item = await act('obtainItem', 'stick', 4);
      const house = await act('buildHouse', 'dirt_shelter');
      return { plan: plan.output, item: item.error, house: house.error };
    }`;
    await w.call('PUT', '/workspace/game/skills/probe.js', { content, base_version: null });
    await w.call('POST', '/run', { skill: 'probe' });
    const [done] = await events(w, 'skill_done');
    assert.deepEqual(done.result, { plan: plan.output, item: 'unknown_action', house: 'unknown_action' });
  } finally { w.close(); }
});

test('door placement checks the upper cell before removing any material', () => {
  let lower = 'oak_planks', upper = 'glass';
  const bot = { blockAt: pos => ({ name: pos.y === 64 ? lower : upper,
    boundingBox: pos.y === 65 && upper === 'air' ? 'empty' : 'block' }) };
  const door = () => beginPlacement(bot, ['oak_door', 2, 64, 4]);
  assert.equal(placementObstacle(door()), 'door_clearance');
  assert.match(placementSummary(placementReport(bot, door())), /上半分.*glass/);
  upper = 'air';
  assert.equal(placementObstacle(door()), undefined);
  lower = upper = 'oak_door';
  assert.equal(placementObstacle(door()), undefined);
  for (const y of [64, 65]) {
    const edit = beginPlacement(bot, ['oak_stairs', 2, y, 4]);
    assert.equal(placementObstacle(edit), 'occupied_door');
    assert.match(placementSummary(placementReport(bot, edit)), /ドアを保持/);
  }
  lower = 'oak_trapdoor';
  assert.equal(placementObstacle(beginPlacement(bot, ['glass', 2, 64, 4])), undefined);
});

test('placement protects stations underfoot and at coordinates, allowing building edits', () => {
  let name = 'crafting_table';
  const bot = { entity: { position: { x: 1.5, y: 64, z: 1.5 } }, blockAt: () => ({ name }) };
  for (name of ['crafting_table', 'furnace', 'blast_furnace', 'smoker']) {
    for (const args of [['oak_planks'], ['oak_planks', 1, 64, 1]]) {
      const start = beginPlacement(bot, args);
      assert.equal(placementObstacle(start), 'occupied_station');
      const report = placementReport(bot, start);
      assert.equal(report.status, 'not_placed');
      assert.equal(report.reason, 'occupied_station');
      assert.match(placementSummary(report), /設備を保持/);
    }
    assert.equal(placementObstacle(beginPlacement(bot, [name])), undefined);
  }
  name = 'oak_planks';
  assert.equal(placementObstacle(beginPlacement(bot, ['glass'])), undefined);
});

test('smelting only closes a newly opened furnace window once', async () => {
  const closed = [];
  const furnace = { type: 'minecraft:furnace' };
  const bot = { currentWindow: furnace, closeWindow(w) { closed.push(w); this.currentWindow = null; } };
  await closeActionWindow(bot, furnace, { smelt: true });
  assert.equal(closed.length, 0);
  await closeActionWindow(bot, null, { smelt: true });
  await closeActionWindow(bot, null, { smelt: true });
  bot.currentWindow = { type: 'minecraft:chest' };
  await closeActionWindow(bot, null, { smelt: true });
  assert.deepEqual(closed, [furnace]);
});

test('placement closes a newly opened support UI without changing inventory itself', async () => {
  const table = { type: 'minecraft:crafting' };
  const bot = { currentWindow: table, closeWindow(w) { assert.equal(w, table); this.currentWindow = null; } };
  const command = { placementStart: { item: 'oak_planks' } };
  assert.equal(await closeActionWindow(bot, table, command), undefined);
  assert.equal(await closeActionWindow(bot, null, {}), undefined);
  assert.equal(bot.currentWindow, table);
  assert.equal(await closeActionWindow(bot, null, command), 'minecraft:crafting');
  assert.equal(bot.currentWindow, null);
});
