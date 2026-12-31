import test from 'node:test';
import assert from 'node:assert/strict';
import { ActionScope } from '../src/mindcraft/action-scope.js';
import { MindcraftRunner, blockedActions, nativeExit } from '../src/mindcraft/runtime.js';
import { EventEmitter } from 'node:events';
import pf from 'mineflayer-pathfinder';
import { doorToggle, PlacedBlocks, protectBuildingRoutes, placementReport, placementSummary } from '../src/world/placement.js';
import { preferExposedBlocks, collectionSummary } from '../src/world/collection.js';
import { Vec3 } from 'vec3';
import { parseCommand } from '../src/protocol.js';
import minecraftData from 'minecraft-data';
import { collectBlock } from '../src/vendor/mindcraft/src/agent/library/skills.js';

test('useOn for a dropped item does not report arrival or start pathfinding', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  runner.direct = true;
  runner.interrupt = () => {};
  let started = false;
  runner.agent = { actions: { async runAction() { started = true; } } };
  const result = await runner.execute({ skill: 'command', args: { text: '!useOn("hand", "item")' },
    useOnDrop: true, token: {} });
  assert.equal(result.ok, false);
  assert.equal(result.reason, 'item_requires_contact');
  assert.match(result.note.output, /picked up on contact/);
  assert.equal(started, false);
});

test('direct survival break rejects known bedrock before starting a dig', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  runner.direct = true;
  runner.interrupt = () => {};
  let started = 0;
  runner.agent = { actions: { async runAction() { started++; return { message: 'done' }; } } };
  runner.bot = { game: { gameMode: 'survival' },
    blockAt: p => p.equals(new Vec3(0, 60, 0)) ? { name: 'bedrock' } : null };
  const dig = y => runner.execute({ skill: 'command', args: { text: `!breakBlockAt(0, ${y}, 0)` },
    breakAt: [0, y, 0], token: {} });
  const result = await dig(60);
  assert.equal(result.ok, false);
  assert.equal(result.reason, 'bedrock');
  assert.match(result.note.output, /bedrock at \(0, 60, 0\)/);
  assert.equal(started, 0);
  await dig(61);
  runner.bot.game.gameMode = 'creative';
  await dig(60);
  assert.equal(started, 2);
});

test('surface exit checks the position and landing even when navigation reports success', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  runner.direct = true;
  runner.interrupt = () => {};
  const entity = { position: new Vec3(1.5, 61, -2.5), onGround: true };
  runner.bot = { entity, game: { minY: -64, height: 384 },
    blockAt: p => ({ name: p.y >= 64 || (p.x === 1 && p.z === -3) ? 'air' : 'stone' }) };
  let arrive = () => {};
  runner.agent = { actions: { runAction: async () => { arrive(); return { message: 'Reached.' }; } } };
  const exit = () => runner.execute({ skill: 'command', args: { text: '!goToSurface()' }, checkShaft: true, token: {} });
  assert.equal((await exit()).reason, 'surface_not_reached');
  arrive = () => { entity.position = new Vec3(2.5, 64, -2.5); };
  assert.equal((await exit()).ok, true);
  entity.position = new Vec3(1.5, 61, -2.5);
  entity.onGround = false;
  assert.equal((await exit()).reason, 'surface_not_reached');
  entity.position = new Vec3(1.5, 61, -2.5);
  arrive = () => {
    entity.position = new Vec3(2.5, 64, -2.5);
    setTimeout(() => { entity.onGround = true; }, 60);
  };
  assert.equal((await exit()).ok, true);
});

test('direct vertical digging stops before bedrock and preserves earlier failures', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  runner.direct = true;
  runner.interrupt = () => {};
  let calls = 0, message = 'Dug down 3 blocks.';
  runner.agent = { actions: { runAction: async () => { calls++; return { message }; } } };
  runner.bot = { entity: { position: new Vec3(0.5, 64, 0.5) }, game: { minY: -64 },
    blockAt: p => ({ name: p.y === 60 ? 'bedrock' : 'stone' }) };
  const dig = () => runner.execute({ skill: 'command', args: { text: '!digDown(30)' }, digDown: 30, token: {} });
  const result = await dig();
  assert.equal(result.ok, false);
  assert.equal(result.reason, 'bedrock');
  assert.match(result.note.output, /limit: 3/);
  message = 'Failed to dig block';
  assert.equal((await dig()).note.output, message);
  runner.bot.entity.position.y = 61;
  assert.match((await dig()).note.output, /limit: 0/);
  assert.equal(calls, 2);
});

test('binding a conversation resets native game history and remembered places',async()=>{
  const runner=new MindcraftRunner(()=>{},null);
  runner.agent={name:'SessionTest',history:{turns:[{content:'previous owner'}]},
    memory_bank:{private:true},npc:{data:{goals:[{name:'stone'}],curr_goal:{name:'wood'}}}};
  await runner.bindCore('http://127.0.0.1:12345','x'.repeat(32));
  assert.deepEqual(runner.agent.history.turns,[]);
  assert.equal(runner.agent.history.memory,'');
  assert.equal(runner.agent.memory_bank.private,undefined);
  assert.deepEqual(runner.agent.npc.data.goals,[]);
  assert.equal(runner.agent.npc.data.curr_goal,null);
});

test('closing a core session still detaches locally when the remote host has already closed', async () => {
  const runner = new MindcraftRunner(()=>{},null);
  runner.coreModel = {cancel:async()=>{throw new Error('ECONNREFUSED');}};
  await runner.unbindCore();
  assert.equal(runner.coreModel,null);
});

test('a late equip completion cannot start digging after an interrupt', async () => {
  let release, digs = 0;
  const bot = { equip: () => new Promise(r => { release = r; }), dig: async () => { digs++; } };
  const scope = new ActionScope(bot);
  const run = scope.run(async () => { await bot.equip(); await bot.dig(); });
  scope.interrupt(); release();
  await assert.rejects(run, /interrupted/);
  await scope.settle();
  assert.equal(digs, 0);
  await scope.run(() => bot.dig());
  assert.equal(digs, 1);
});

test('new action ownership does not reactivate the old continuation', async () => {
  let release, attacks = 0;
  const bot = { equip: () => new Promise(r => { release = r; }), attack: () => { attacks++; } };
  const scope = new ActionScope(bot);
  const old = scope.run(async () => { await bot.equip(); bot.attack(); });
  scope.interrupt();
  scope.run(() => bot.attack());
  release(); await old;
  assert.equal(attacks, 1);
});

test('stop reaches the native action manager even while inference cancellation is pending', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  let release, interrupted = false, stopped = false;
  runner.coreModel = { cancel: () => new Promise(r => { release = r; }) };
  runner.interrupt = () => { interrupted = true; };
  runner.agent = { actions: { cancelResume() {}, async stop() { stopped = true; } } };
  const halt = runner.halt();
  assert.equal(interrupted, true);
  assert.equal(stopped, true);
  release();
  await halt;
});

test('coordinate movement samples the body after execution, flooring negative coordinates', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  const bot = { entity: { position: new Vec3(0.5, 64, 0.5) }, inventory: { items: () => [] }, entities: {} };
  runner.bot = bot;
  runner.direct = true;
  runner.agent = { actions: { async runAction() {
    bot.entity.position = new Vec3(0.5, 64, -1.92);
    return { message: 'done' };
  } } };
  const note = await runner.command({ args: { text: '!goToCoordinates(0, 64, -3, 1)' },
    destination: [0, 64, -3], token: { signal: new AbortController().signal } });
  assert.deepEqual(note.movement, { destination: [0, 64, -3], feet: [0, 64, -2] });
});

test('fast script actions are spaced and a stopped command never reaches Mindcraft', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  const starts = [];
  runner.direct = true;
  runner.agent = { actions: { async runAction() { starts.push(performance.now()); return { message: 'done' }; } } };
  const command = () => ({ args: { text: '!goToCoordinates(1, 64, 2, 1)' }, inSkill: 1, token: {} });
  for (let i = 0; i < 7; i++) await runner.command(command());
  assert.equal(starts.length, 7);
  assert.ok(starts.slice(1).every((start, i) => start - starts[i] >= 20));
  const next = command();
  const pending = runner.command(next);
  next.token.cancelled = true;
  await assert.rejects(pending, /stopped/);
  assert.equal(starts.length, 7);
});

test('a door click waits for both halves and cleans up even on cancellation', async () => {
  const open = [false, false];
  const bot = Object.assign(new EventEmitter(), {
    blockAt: p => p.y < 64 ? { name: 'stone' } : {
      name: 'oak_door', getProperties: () => ({ half: p.y === 65 ? 'upper' : 'lower', open: open[p.y - 64] })
    }
  });
  assert.equal(doorToggle(bot, [0, 63, 0]), undefined);
  const control = new AbortController();
  const toggle = doorToggle(bot, [0, 65, 0]);
  open[1] = true;
  const result = toggle(control.signal);
  bot.emit('blockUpdate');
  assert.equal(bot.listenerCount('blockUpdate'), 1);
  open[0] = true;
  bot.emit('blockUpdate');
  assert.equal((await result).reason, 'confirmed');
  assert.equal((await doorToggle(bot, [0, 64, 0])(control.signal, 1)).reason, 'timeout');
  const close = doorToggle(bot, [0, 64, 0]);
  open.fill(false);
  assert.equal((await close(control.signal)).reason, 'confirmed');
  const pending = doorToggle(bot, [0, 64, 0])(control.signal);
  control.abort();
  assert.equal((await pending).reason, 'cancelled');
  assert.deepEqual(bot.eventNames(), []);
});

test('coordinate navigation can pass open doors but cannot mine either half', async () => {
  const bot = Object.assign(new EventEmitter(), { entity: { position: new Vec3(0, 64, 0) } });
  let open = true;
  const original = {
    getBlock: () => ({ name: 'oak_door', getProperties: () => ({ open }), physical: true, safe: false }),
    blocksToAvoid: new Set(), safeToBreak: () => true
  };
  const path = bot.pathfinder = {
    movements: original,
    setMovements(m) { this.movements = m; },
    *getPathFromTo() { yield { result: { status: 'noPath' } }; },
    async goto() {
      const block = this.movements.getBlock();
      assert.equal(this.movements.safeToBreak(block), false);
      assert.equal(this.movements.safeToBreak({ name: 'stone' }), true);
      assert.equal(block.safe, open);
      assert.equal(block.physical, !open);
    }
  };
  protectBuildingRoutes(bot, () => ({ destination: [-4, 64, 0] }));
  await path.goto({});
  open = false;
  await path.goto({});
  assert.equal(path.movements, original);
});

test('coordinate movement keeps supplies when walking is possible and retains a way out otherwise', async () => {
  const bot = { entity: { position: new Vec3(0, 64, 0) } };
  const original = { canDig: true, scafoldingBlocks: [4] };
  let status = 'success';
  const pf = bot.pathfinder = {
    movements: original,
    setMovements(m) { this.movements = m; },
    *getPathFromTo(m, start, goal) {
      assert.equal(m.canDig, false);
      assert.deepEqual(m.scafoldingBlocks, []);
      assert.equal(start, bot.entity.position);
      yield { result: { status } };
    },
    async goto() { return this.movements; }
  };
  protectBuildingRoutes(bot, () => ({ destination: [-3, 64, 0] }));
  const walk = await pf.goto({});
  assert.equal(walk.canDig, false);
  assert.deepEqual(walk.scafoldingBlocks, []);
  for (status of ['noPath', 'partial', 'timeout']) {
    const fallback = await pf.goto({});
    assert.equal(fallback.canDig, true);
    assert.deepEqual(fallback.scafoldingBlocks, [4]);
  }
  assert.equal(pf.movements, original);
});

test('travel to a loose drop or its former block never falls back to digging', async () => {
  const drop = { id: 5, position: new Vec3(4.24, 64, 0.24) };
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 64, 0.5) }, entities: { 5: drop }, blockAt: () => ({ name: 'air' })
  });
  const original = { canDig: true, scafoldingBlocks: [4] };
  const pf = bot.pathfinder = {
    movements: original,
    setMovements(m) { this.movements = m; },
    *getPathFromTo() { yield { result: { status: 'noPath' } }; },
    async goto() { return this.movements; }
  };
  const placed = new PlacedBlocks(bot);
  placed.rememberRemoval([3, 66, 0], drop);
  let command;
  protectBuildingRoutes(bot, () => command, placed);
  for (const destination of [[3, 66, 0], [3.39, 66.16, 0.72], [4.24, 64, 0.24]]) {
    command = { destination };
    const route = await pf.goto({});
    assert.equal(command.pickupWalk, true);
    assert.equal(route.canDig, false);
    assert.deepEqual(route.scafoldingBlocks, []);
    assert.equal(pf.movements, original);
  }
  command = { destination: [3, 65, 0] };
  assert.equal((await pf.goto({})).canDig, true);
  delete bot.entities[5];
  command = { destination: [3, 66, 0] };
  assert.equal((await pf.goto({})).canDig, true);
});

test('placement movement preserves blocks, records route changes and restores the original movement', async () => {
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0.5, 64, 0.5) }, blockAt: () => ({ name: 'air' })
  });
  const original = new pf.Movements({ registry: minecraftData('1.21.11') });
  const goal = new pf.goals.GoalNear(2, 69, 0, 4);
  let start, blocked = false;
  const path = bot.pathfinder = {
    movements: original,
    setMovements(m) { this.movements = m; },
    async goto() { return this.movements; },
    setGoal(g) {
      this.goal = g;
      if (!g) return;
      assert.equal(this.movements.safeToBreak({}), false);
      assert.deepEqual(this.movements.scafoldingBlocks, []);
      assert.equal(g.isEnd(new Vec3(1, 65, 1)), true);
      bot.emit('path_update', { status: 'partial', path: [] });
      if (blocked) return bot.emit('path_update', blocked);
      queueMicrotask(() => bot.emit('goal_reached', g));
      bot.emit('blockUpdate', { name: 'oak_planks' }, { name: 'air', position: new Vec3(2, 66, 0) });
    }
  };
  protectBuildingRoutes(bot, () => ({ placementStart: start }));
  assert.equal(await path.goto(goal), original);
  start = { target: [2, 69, 0], item: 'oak_planks', before: 'air' };
  await path.goto(goal);
  assert.deepEqual(start.route_changes, [{ target: [2, 66, 0], before: 'oak_planks', after: 'air' }]);
  assert.equal(goal.rangeSq, 16);
  assert.equal(path.goal, null);
  assert.equal(path.movements, original);
  assert.equal(placementReport(bot, start).reason, undefined);
  blocked = { status: 'noPath', path: [] };
  await path.goto(goal);
  assert.equal(placementReport(bot, start).reason, 'no_build_route');
  assert.equal(placementReport({ blockAt: () => ({ name: start.item }) }, start).reason, undefined);
  blocked = { status: 'timeout', path: [{}] };
  await assert.rejects(path.goto(goal), /Timeout/);
  assert.equal(placementReport(bot, start).reason, 'route_timeout');
  blocked = { status: 'noPath', path: [{}] };
  await assert.rejects(path.goto(goal), /NoPath/);
  for (const event of ['goal_updated', 'goal_reached', 'path_stop', 'path_update'])
    assert.equal(bot.listenerCount(event), 0);
  assert.equal(path.movements, original);
  assert.equal(bot.listenerCount('blockUpdate'), 0);
  const report = placementReport(bot, start);
  assert.equal(report.reason, 'no_build_route');
  assert.match(placementSummary(report), /経路/);
  start = null;
  assert.equal(await path.goto(goal), original);
});

test('cancelling an unfinished placement search releases listeners and respects a replacement goal', async () => {
  const bot = new EventEmitter();
  const original = {};
  const path = bot.pathfinder = {
    movements: original,
    goto() { assert.fail('placement must wait for a final search result'); },
    setMovements(m) { this.movements = m; },
    setGoal(goal) {
      this.goal = goal;
      bot.emit('goal_updated', goal);
    }
  };
  const start = { route_search: { status: 'noPath', steps: 0 } };
  protectBuildingRoutes(bot, () => ({ placementStart: start }));
  const pending = path.goto({});
  assert.equal(start.route_search, undefined);
  bot.emit('path_update', { status: 'partial', path: [] });
  await Promise.resolve();
  const next = {};
  path.setGoal(next);
  bot.emit('path_update', { status: 'noPath', path: [] });
  await assert.rejects(pending, /GoalChanged/);
  assert.equal(path.goal, next);
  assert.equal(path.movements, original);
  assert.equal(start.route_search.status, 'partial');
  assert.deepEqual(bot.eventNames(), []);

  const stopped = path.goto({});
  bot.emit('path_stop');
  await assert.rejects(stopped, /PathStopped/);
  assert.equal(path.goal, null);
  assert.deepEqual(bot.eventNames(), []);
});

test('collection prefers a visible reachable candidate over its floor without bypassing exclusions', () => {
  const floor = new Vec3(0, 62, 0), exposed = new Vec3(3, 63, 0);
  const blocks = [floor, new Vec3(1, 63, 0), new Vec3(2, 63, 0), exposed, new Vec3(5, 63, 0)]
    .map(position => ({ name: 'stone', position }));
  const bot = {
    entity: { position: new Vec3(0.5, 64, 0.5) },
    canSeeBlock: b => b.position.x !== 2, canDigBlock: () => true,
    world: { raycast: () => ({ position: floor }) },
    findBlocks({ matching, count }) {
      assert.ok(matching({ name: 'stone' }));
      return blocks.filter(matching).slice(0, count).map(b => b.position);
    }
  };
  let action = { collection: ['cobblestone', 1] };
  preferExposedBlocks(bot, () => action);
  const query = { count: 1, maxDistance: 64, matching: b => b.position?.x !== 1 };
  assert.deepEqual(bot.findBlocks(query), [exposed]);
  assert.equal(action.exposedChoices, 1);
  bot.canSeeBlock = () => false;
  bot.world.raycast = (eye, direction, reach) => {
    assert.equal(reach, 4.5);
    const hit = eye.plus(direction.scaled((64 - eye.y) / direction.y));
    return { position: Math.abs(hit.x - 3.5) < 0.01 ? exposed : floor };
  };
  assert.deepEqual(bot.findBlocks(query), [exposed]);
  bot.world.raycast = () => null;
  assert.deepEqual(bot.findBlocks(query), [floor]);
  assert.deepEqual(bot.findBlocks({ ...query, count: 2 }), [floor, blocks[2].position]);
  assert.deepEqual(bot.findBlocks({ ...query, point: floor }), [floor]);
  action = null;
  assert.deepEqual(bot.findBlocks(query), [floor]);
  action = { collection: ['cobblestone', 1] };
  bot.canDigBlock = b => b.position !== exposed;
  assert.deepEqual(bot.findBlocks(query), [floor]);
  assert.equal(action.exposedChoices, undefined);
});

test('collection excludes the actual support of a surviving upright torch once', () => {
  const pos = new Vec3(1, 64, 0);
  const cells = new Map([[64, 'torch'], [63, 'stone']]);
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0, 64, 0) },
    blockAt: p => cells.has(p.y) && { name: cells.get(p.y), position: p }
  });
  const built = new PlacedBlocks(bot);
  built.record({ item: 'torch', target: [1, 64, 0], status: 'placed' });
  assert.equal(built.reserve('oak_log'), undefined);
  const reservation = built.reserve('cobblestone');
  assert.deepEqual(bot.reserved, [{ min: [1, 63, 0], max: [1, 63, 0] }]);
  reservation.release();
  cells.set(63, 'cobblestone');
  built.record({ item: 'cobblestone', target: [1, 63, 0], status: 'placed' });
  const overlapping = built.reserve('cobblestone');
  assert.equal(overlapping.count, 1);
  overlapping.release();
  bot.emit('blockUpdate', null, { name: 'air', position: pos });
  cells.set(63, 'stone');
  assert.equal(built.reserve('cobblestone'), undefined);
});

test('loose material from a direct edit temporarily protects adjacent supported caps only', () => {
  const name = 'stone_bricks';
  const drop = { id: 9, position: new Vec3(0.13, 64, 3.65), getDroppedItem: () => ({ name }) };
  const bot = Object.assign(new EventEmitter(), {
    entities: { 9: drop }, entity: { position: new Vec3(0.5, 64, 0.5) },
    blockAt: p => {
      const post = Math.abs(p.x) === 1 && p.z === 3 && p.y <= 66 && p.y >= 63;
      const floating = p.x === 0 && p.z === 2 && p.y === 66;
      const spare = p.x === -4 && p.z === 0 && p.y === 64;
      return { position: p, name: post || floating || spare ? name : p.y < 64 ? 'stone' : 'air' };
    }
  });
  const built = new PlacedBlocks(bot);
  const target = [0, 66, 3];
  assert.equal(built.reserve(name), undefined);
  built.rememberRemoval(target, drop);
  assert.equal(built.reserve('oak_log'), undefined);
  const held = built.reserve(name);
  assert.deepEqual(bot.reserved.map(box => box.min),
    [-1, 1].flatMap(x => [65, 64, 63, 66].map(y => [x, y, 3])));
  held.release();
  assert.equal(bot.reserved, undefined);
  drop.position.z = 12;
  assert.equal(built.reserve(name), undefined);
  drop.position.z = 3;
  bot.entities[9] = { ...drop };
  assert.equal(built.reserve(name), undefined);
  built.rememberRemoval(target, bot.entities[9]);
  bot.emit('respawn');
  assert.equal(built.reserve(name), undefined);
});

test('loose matching material protects exposed wall ends across a supported gap, leaving isolated supply', () => {
  for (const [dx, dz] of [[0, 1], [1, 0]]) {
    const name = 'oak_planks';
    const drop = { id: 42, position: new Vec3(0.3, 64, 3.7), getDroppedItem: () => ({ name }) };
    const middle = new Vec3(-2, 64, -2);
    const a = middle.offset(dx, 0, dz), b = middle.offset(-dx, 0, -dz);
    const spare = new Vec3(4, 64, 0);
    const cells = new Map([a, b, spare].map(p => [p.toString(), name]));
    const bot = Object.assign(new EventEmitter(), {
      entity: { position: new Vec3(0.5, 64, 0.5) }, entities: { 42: drop },
      registry: { blocksByName: { [name]: { id: 23 } } },
      findBlocks: options => {
        assert.equal(options.matching, 23);
        return [a, b, spare];
      },
      blockAt: p => {
        const block = cells.get(p.toString()) ?? (p.y === 63 ? 'stone' : 'air');
        return { name: block, position: p, boundingBox: block === 'air' ? 'empty' : 'block' };
      }
    });
    const built = new PlacedBlocks(bot);
    assert.equal(built.reserve(name), undefined);
    built.rememberRemoval([0, 66, 3], drop);
    assert.equal(built.reserve('stone_bricks'), undefined);
    const held = built.reserve(name);
    assert.equal(held.count, 2);
    assert.deepEqual(bot.reserved.map(box => box.min), [b, a].map(p => [p.x, p.y, p.z]));
    held.release();
    for (const [p, block] of [[middle, 'stone'], [middle.offset(0, -1, 0), 'air'],
      [b.offset(0, 1, 0), 'stone'], [a.offset(dz, 0, dx), 'stone']]) {
      cells.set(p.toString(), block);
      assert.equal(built.reserve(name), undefined);
      cells.delete(p.toString());
    }
    delete bot.entities[42];
    assert.equal(built.reserve(name), undefined);
  }
});

test('collection protects an existing post and one footing only while its placed cap survives', () => {
  const cells = new Map();
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0, 64, 0) },
    blockAt: p => ({ position: p, name: cells.get(p.toString()) ?? (p.y < 64 ? 'stone' : 'air') })
  });
  const built = new PlacedBlocks(bot);
  const cap = new Vec3(-1, 66, 3);
  const brick = 'stone_bricks';
  for (let dy = 0; dy >= -4; dy--) cells.set(cap.offset(0, dy, 0).toString(), brick);
  cells.set(new Vec3(-4, 64, 0).toString(), brick);
  built.record({ status: 'placed', target: [-1, 66, 3], item: brick });
  const reservation = built.reserve(brick);
  assert.deepEqual(bot.reserved.map(box => box.min), [66, 65, 64, 63].map(y => [-1, y, 3]));
  reservation.release();
  assert.equal(bot.reserved, undefined);
  cells.set(cap.offset(0, -2, 0).toString(), 'air');
  const floating = built.reserve(brick);
  assert.equal(floating.count, 2);
  floating.release();
  cells.set(cap.offset(0, -1, 0).toString(), 'oak_planks');
  const different = built.reserve(brick);
  assert.equal(different.count, 1);
  different.release();
  cells.set(cap.offset(0, -1, 0).toString(), brick);
  for (const [x, z] of [[1, 0], [0, 1]]) cells.set(cap.offset(x, -1, z).toString(), brick);
  const floor = built.reserve(brick);
  assert.equal(floor.count, 1);
  floor.release();
  bot.emit('blockUpdate', null, { name: 'air', position: cap });
  assert.equal(built.reserve(brick), undefined);
});

test('only confirmed self-placements are reserved during collection', async () => {
  const existing = [{ min: [9, 64, 0], max: [9, 64, 0] }];
  const position = new Vec3(2, 64, 1);
  const plank = { name: 'oak_planks', position };
  const bot = Object.assign(new EventEmitter(), {
    entity: { position: new Vec3(0, 64, 0) }, registry: minecraftData('1.21.11'),
    pathfinder: { setMovements() {} }, reserved: existing, output: '',
    blockAt: () => plank,
    findBlocks({ matching }) {
      assert.equal(matching({ name: plank.name, position: null }), true);
      assert.equal(matching(plank), false);
      return [];
    }
  });
  const built = new PlacedBlocks(bot);
  const cell = { item: plank.name, target: [2, 64, 1] };
  built.record({ ...cell, status: 'already_present' });
  assert.equal(built.reserve(plank.name), undefined);
  built.record({ ...cell, status: 'placed' });
  assert.equal(built.reserve('oak_log'), undefined);
  const reserved = built.reserve(plank.name);
  assert.equal(reserved.count, 1);
  assert.equal(bot.reserved[0], existing[0]);
  await collectBlock(bot, plank.name, 1);
  assert.match(bot.output, /No oak_planks nearby/);
  assert.match(collectionSummary({ collection: { block: plank.name, requested: 1,
    reason: 'no_nearby_block', protected_cells: 1 } }), /構造物とその支えのうち1マス/);
  reserved.release();
  assert.equal(bot.reserved, existing);
  bot.emit('blockUpdate', plank, { name: 'air', position });
  assert.equal(built.reserve(plank.name), undefined);
  built.record({ ...cell, status: 'placed' });
  bot.emit('respawn');
  assert.equal(built.reserve(plank.name), undefined);
});

test('native collection tolerates Mineflayer palette entries before checking actual blocks', async () => {
  let searches = 0;
  const bot = { registry: minecraftData('1.21.11'), output: '',
    pathfinder: { setMovements() {}, getPathTo() {} }, dig() {}, placeBlock() {},
    findBlocks({ matching }) {
      searches++;
      assert.equal(matching({ name: 'oak_planks', position: null }), false);
      assert.equal(matching({ name: 'oak_log', position: null }), true);
      return [];
    } };
  await collectBlock(bot, 'oak_log', 1);
  assert.equal(searches, 1);
  assert.match(bot.output, /No oak_log nearby/);
});

test('the benchmark body can block extra Mindcraft commands, such as the plan executor', () => {
  const defaults = blockedActions({});
  assert.ok(!defaults.includes('!obtainItem'));
  assert.deepEqual(blockedActions({ CIEL_MINDCRAFT_BLOCKED_ACTIONS: ' !obtainItem, ' }), [...defaults, '!obtainItem']);
  assert.throws(() => blockedActions({ CIEL_MINDCRAFT_BLOCKED_ACTIONS: 'obtainItem' }), /Invalid/);
});

test('the upstream restart after smelting resyncs the inventory instead of disconnecting', async () => {
  const stops = [], synced = [];
  const bot = { inventory: { id: 0 }, _syncWindow: async window => { synced.push(window.id); } };
  const exit = nativeExit(bot, msg => stops.push(msg));
  await exit('Safely restarting to update inventory.');
  assert.deepEqual([stops, synced], [[], [0]]);
  exit('Infinite action loop detected, shutting down.');
  assert.deepEqual(stops, ['Infinite action loop detected, shutting down.']);
  const hung = nativeExit({ inventory: { id: 0 }, _syncWindow: () => new Promise(() => {}) }, msg => stops.push(msg), 10);
  await hung('Safely restarting to update inventory.');
  assert.equal(stops.length, 1);
});

test('a work waits for the reply a mode asks for after interrupting its action', async () => {
  const runner = new MindcraftRunner(() => {}, null);
  const order = [];
  const agent = { shut_up: false, actions: { executing: false }, self_prompter: { loop_active: false, isActive: () => false, start() {} },
    async handleMessage(source, text) {
      if (source === 'system') {
        await new Promise(r => setTimeout(r, 300));
        order.push('reply'); runner.nativeResponse = 'carried on';
        return;
      }
      order.push('first');
      // The unstuck mode runs as its own action, then calls handleMessage, awaited by no one.
      const mode = new Promise(r => setTimeout(r, 150));
      runner.modeActions.add(mode);
      mode.then(() => runner.modeActions.delete(mode));
      void mode.then(() => agent.handleMessage('system', '(AUTO MESSAGE) interrupted by unstuck'));
    } };
  runner.agent = agent;
  runner.trackReplies(agent);
  runner.coreModel = {};
  runner.activity = () => {};
  runner.bot = { inventory: { items: () => [] } };
  const pending = runner.pursue({ args: { request: 'make a farm' }, token: { cancelled: false } });
  await new Promise(r => setTimeout(r, 10));
  const result = await pending;
  assert.deepEqual(order, ['first', 'reply']);
  assert.equal(result.response, 'carried on');
});

function selfPromptingAgent(runner, replies) {
  // A fake upstream agent: its self-prompter asks the model in a loop until it says !endGoal or stops.
  const asked = [];
  const agent = { shut_up: false, actions: { executing: false },
    self_prompter: { loop_active: false, state: 0, isActive() { return this.state === 1; },
      start(goal) { this.state = 1; this.loop_active = true; asked.push(goal);
        void (async () => { while (this.state === 1) await agent.handleMessage('system', `You are self-prompting with the goal: '${goal}'. Respond:`, -1);
          this.loop_active = false; })(); },
      async stop() { this.state = 0; } },
    async handleMessage(source, text) {
      await new Promise(r => setTimeout(r, 5));
      const reply = replies.shift() ?? { say: 'Done.', command: '!endGoal' };
      runner.nativeResponse = reply.say + (reply.command ? ` ${reply.command}` : '');
      if (reply.command) { agent.onCommand?.(reply.command); if (reply.command === '!endGoal') agent.self_prompter.state = 0; }
      return Boolean(reply.command);
    } };
  agent.onCommand = command => { if (runner.current && command === '!endGoal') runner.current.goalEnded = true; };
  return { agent, asked };
}

test('a work the model stops without saying it is done carries on by itself until it says so', async () => {
  const runner = new MindcraftRunner(() => {}, 'Owner');
  const { agent, asked } = selfPromptingAgent(runner, [
    { say: '今は自動で組み立てられないのです。手でなら進められますよ。' },
    { say: '木を集めます。', command: '!collectBlocks("oak_log", 4)' },
    { say: 'できました。', command: '!endGoal' }]);
  runner.agent = agent; runner.trackReplies(agent);
  runner.coreModel = {}; runner.activity = () => {}; runner.bot = { inventory: { items: () => [] } };
  const c = { id: 1, skill: 'pursue', args: { request: '小屋を作って' }, token: { cancelled: false } };
  runner.current = c;
  const done = await runner.pursue(c);
  assert.deepEqual(asked, ['小屋を作って']);
  assert.equal(done.goal_done, true);
  assert.equal(done.stalled, undefined);
});

test('carrying on by itself, a reply of words only stops at once and the work ends unfinished', async () => {
  const runner = new MindcraftRunner(() => {}, 'Owner');
  const { agent } = selfPromptingAgent(runner, [
    { say: '手でなら進められます。' },
    { say: '次の指示をくださいね。' }]);
  runner.agent = agent; runner.trackReplies(agent);
  runner.coreModel = {}; runner.activity = () => {}; runner.bot = { inventory: { items: () => [] } };
  const c = { id: 2, skill: 'pursue', args: { request: '小屋を作って' }, token: { cancelled: false } };
  runner.current = c;
  const done = await runner.pursue(c);
  assert.equal(done.stalled, true);
  assert.equal(done.goal_done, undefined);
  assert.equal(done.response, '次の指示をくださいね。');
});

test('only model dialogue is voiced, without action syntax or cancelled output', async () => {
  const events=[];
  const runner=new MindcraftRunner((kind,event)=>events.push({kind,...event}),'Owner');
  const agent={shut_up:false};
  runner.current={id:1,request_id:'r',token:{cancelled:false}};
  runner.bindSpeech(agent);
  await agent.openChat('Picking up item!');
  assert.equal(events.length,0);
  await agent.routeResponse('Owner','I will find wood. !collectBlocks("oak_log", 2)');
  assert.equal(events.length,1);
  assert.equal(events[0].text,'I will find wood.');
  runner.current.token.cancelled=true;
  await agent.routeResponse('Owner','Old response');
  assert.equal(events.length,1);
});

test('a pursue left at a plan choice says so, and the owner speaks into the running pursue', async () => {
  const runner = new MindcraftRunner(() => {}, 'Owner');
  const heard = [];
  let reply;
  const agent = { shut_up: false, actions: { executing: false }, self_prompter: { loop_active: false, isActive: () => false, start() {} },
    async handleMessage(source, text) {
      heard.push([source, text]);
      if (text === 'shear them') { runner.bot.pendingChoice = null; runner.nativeResponse = 'Shearing them.'; return; }
      runner.bot.pendingChoice = { question: 'how to get 3 white_wool', options: { 'kill:sheep': () => {}, 'shear:sheep': () => {} } };
      runner.nativeResponse = 'Kill or shear?';
      reply = new Promise(r => setTimeout(r, 100));
      await reply;
    } };
  runner.agent = agent;
  runner.trackReplies(agent);
  runner.coreModel = {};
  runner.activity = () => {};
  runner.bot = { inventory: { items: () => [] } };
  const c = { id: 3, skill: 'pursue', args: { request: 'Build a dirt shelter.' }, token: { cancelled: false } };
  runner.current = c;
  const asked = await runner.pursue(c);
  assert.deepEqual(asked.waiting_owner, { choice: 'how to get 3 white_wool', options: ['kill:sheep', 'shear:sheep'] });
  assert.equal(runner.tell(9, 'not this one'), false);
  const again = runner.pursue({ ...c, args: { request: 'shear them' } });
  const done = await again;
  assert.equal(done.waiting_owner, undefined);
  assert.equal(runner.tell(3, 'shear them'), true);
  await new Promise(r => setTimeout(r, 10));
  assert.deepEqual(heard.map(h => h[0]), ['Owner', 'Owner', 'Owner']);
});
