import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { openForSmelting } from '../src/vendor/mindcraft/src/agent/library/furnace.js';

const lit = { getProperties: () => ({ lit: true }) };
const send = (client, value, windowId = 5, property = 0) =>
  client.emit('craft_progress_bar', { windowId, property, value });

test('burn time can arrive before openFurnace resolves and without total duration', async () => {
  for (const [ticks, items] of [[0, 0], [200, 0], [600, 2], [620, 3], [1380, 6]]) {
    const client = new EventEmitter();
    const bot = { _client: client, async openFurnace() {
      send(client, ticks);
      send(client, 1600, 5, 1);
      send(client, 1600, 6);
      return { id: 5 };
    } };
    assert.equal((await openForSmelting(bot, lit)).burning, items);
    assert.deepEqual(client.eventNames(), []);
  }
});

test('only the active window counts and all listeners are removed', async () => {
  for (const mode of ['update', 'close', 'timeout']) {
    const client = new EventEmitter();
    const furnace = Object.assign(new EventEmitter(), { id: 5 });
    const pending = openForSmelting({ _client: client, openFurnace: async () => furnace }, lit, 10);
    await Promise.resolve();
    send(client, 1300, 3);
    if (mode === 'update') send(client, 1250);
    if (mode === 'close') furnace.emit('close');
    assert.equal((await pending).burning, mode === 'update' ? 6 : 0);
    assert.deepEqual(client.eventNames(), []);
    assert.deepEqual(furnace.eventNames(), []);
  }
});

test('cold blocks skip monitoring and failed opens release the listener', async () => {
  assert.equal((await openForSmelting({ openFurnace: async () => ({}) }, {})).burning, 0);
  const client = new EventEmitter();
  const bot = { _client: client, async openFurnace() { throw new Error('closed'); } };
  await assert.rejects(openForSmelting(bot, lit), /closed/);
  assert.deepEqual(client.eventNames(), []);
});
