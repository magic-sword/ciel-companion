import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createRequire } from 'node:module';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { indexUniformSections } from '../src/search-palette.js';

const require = createRequire(import.meta.url);
const registry = require('prismarine-registry')('1.21.11');
const World = require('prismarine-world')(registry);
const Chunk = require('prismarine-chunk')(registry);

test('real findBlocks skips uniform misses and sees later block changes and loaded columns', () => {
  const bot = Object.assign(new EventEmitter(), {
    registry, _client: new EventEmitter(), supportFeature: name => registry.supportFeature(name),
    entity: { position: new Vec3(0, 64, 0) }, game: { minY: -64, height: 384 }
  });
  require('mineflayer/lib/plugins/blocks')(bot, {});
  bot.world = new World(null).sync;
  bot.world.setColumn(0, 0, new Chunk());
  const at = bot.blockAt;
  let visits = 0;
  bot.blockAt = (...args) => { visits++; return at(...args); };
  const log = registry.blocksByName.oak_log;
  const search = () => bot.findBlocks({ matching: log.id, maxDistance: 64, count: 1 });
  assert.deepEqual(search(), []);
  assert.ok(visits >= 4096);
  indexUniformSections(bot);
  bot.world.setColumn(-1, 0, new Chunk());
  bot.emit('chunkColumnLoad', new Vec3(-16, 0, 0));
  visits = 0;
  assert.deepEqual(search(), []);
  assert.equal(visits, 0);
  const position = new Vec3(-2, 64, 1);
  bot.world.setBlockStateId(position, log.defaultState);
  assert.deepEqual(search(), [position]);
  bot.world.setBlockStateId(position, 0);
  assert.deepEqual(search(), []);
});
