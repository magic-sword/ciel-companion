import test from 'node:test';
import assert from 'node:assert/strict';
import { protectCraftMaterials } from '../src/world/craft-route.js';

test('protect only the recipe ingredients on a viable route and restore movement rules', async () => {
  let stone = 8;
  let craft = null, status = 'success', plans = 0;
  const original = { scafoldingBlocks: [1, 2], exclusionAreasBreak: [() => 3] };
  const pathfinder = {
    movements: original,
    setMovements(m) { this.movements = m; },
    *getPathFromTo(route) {
      plans++;
      assert.equal(route.countScaffoldingItems(), Math.max(0, stone - 8 * craft[1]));
      assert.equal(route.getScaffoldingItem()?.type, stone > 8 * craft[1] ? 2 : undefined);
      const [prior, extra] = route.exclusionAreasBreak;
      assert.equal(prior(), 3);
      assert.equal(extra({ name: 'stone' }), 0);
      assert.equal(extra({ name: 'oak_planks' }), 100);
      yield { result: { status } };
    },
    async goto(goal) {
      if (goal === 'abort') throw Error('interrupted');
      if (goal === 'replace') this.movements = { scafoldingBlocks: [] };
      return this.movements.getScaffoldingItem ? ['protected'] : this.movements.scafoldingBlocks;
    },
  };
  const bot = { pathfinder, entity: {},
    inventory: { count: type => type === 2 ? stone : 0, items: () => [{ type: 2, count: stone }] }, registry: { itemsByName: { furnace: { id: 4 } } },
    recipesFor: () => [{ delta: [{ id: 2, count: -8 }, { id: 4, count: 1 }] }] };
  protectCraftMaterials(bot, () => craft);
  assert.deepEqual(await pathfinder.goto('walk'), [1, 2]);
  craft = ['unknown', 1];
  assert.deepEqual(await pathfinder.goto('table'), [1, 2]);
  assert.equal(plans, 0);
  craft = ['furnace', 1];
  assert.deepEqual(await pathfinder.goto('table'), ['protected']);
  stone = 14;
  assert.deepEqual(await pathfinder.goto('table'), ['protected']);
  craft = ['furnace', 2];
  assert.deepEqual(await pathfinder.goto('table'), ['protected']);
  assert.equal(pathfinder.movements, original);
  status = 'partial';
  assert.deepEqual(await pathfinder.goto('table'), [1, 2]);
  status = 'success';
  await assert.rejects(pathfinder.goto('abort'), /interrupted/);
  assert.equal(pathfinder.movements, original);
  assert.deepEqual(await pathfinder.goto('replace'), []);
  assert.notEqual(pathfinder.movements, original);
});
