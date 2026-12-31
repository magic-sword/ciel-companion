import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { burningCapacity } from '../src/vendor/mindcraft/src/agent/library/furnace.js';

const lit = { getProperties: () => ({ lit: true }) };

test('burning capacity counts only complete batches with time to insert input', async () => {
  for (const [fuelSeconds, items] of [[null, 0], [NaN, 0], [0, 0], [10, 0], [30, 2], [31, 3], [69, 6]]) {
    assert.equal(await burningCapacity({ fuelSeconds }, {}), items);
  }
});

test('a lit furnace can report its remaining heat after the window opens', async () => {
  const furnace = new EventEmitter();
  const pending = burningCapacity(furnace, lit);
  furnace.fuelSeconds = 0;
  furnace.emit('update');
  furnace.fuelSeconds = 64;
  furnace.emit('update');
  assert.equal(await pending, 6);
  assert.deepEqual(furnace.eventNames(), []);
});

test('missing heat data or closing the window never grants free fuel', async () => {
  for (const close of [false, true]) {
    const furnace = new EventEmitter();
    const pending = burningCapacity(furnace, lit, 5);
    if (close) furnace.emit('close');
    assert.equal(await pending, 0);
    assert.deepEqual(furnace.eventNames(), []);
  }
});
