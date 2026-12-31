import test from 'node:test';
import assert from 'node:assert/strict';
import * as mc from '../src/vendor/mindcraft/src/utils/mcdata.js';

import { heldRecipe } from '../src/world/recipe-query.js';

// mcdata.js loads recipe data at login; load the body's version directly.
mc.useVersion('1.21.11');

const steps = plan => plan.split('\n').filter(line => /^(Craft|Mine|Smelt) /.test(line));
const index = (lines, pattern) => lines.findIndex(line => pattern.test(line));

test('stone bricks require smelting only missing stone and budgeting for an absent furnace', () => {
  const stock = { cobblestone: 12, coal: 1, wooden_pickaxe: 1 };
  const plan = (inventory, furnace) => steps(mc.getDetailedCraftingPlan('stone_bricks', 4, inventory,
    { crafting_table: true, furnace }));
  const bricks = 'Craft 4 stone -> 4 stone_bricks';
  assert.deepEqual(plan(stock, false), [
    'Craft 8 cobblestone -> 1 furnace', 'Smelt 4 cobblestone in a furnace with fuel -> 4 stone', bricks,
  ]);
  assert.deepEqual(plan({ ...stock, stone: 2 }, true), [
    'Smelt 2 cobblestone in a furnace with fuel -> 2 stone', bricks,
  ]);
  assert.deepEqual(plan({ stone: 4 }, false), [bricks]);
  assert.deepEqual(stock, { cobblestone: 12, coal: 1, wooden_pickaxe: 1 });
});

test('held recipes account for yields, alternatives, workstations and already owned inputs', () => {
  const axes = inventory => heldRecipe('wooden_axe', 2, inventory, true);
  assert.deepEqual(axes({ birch_log: 2 }), [
    { item: 'birch_planks', runs: 2, inputs: { birch_log: 2 }, output: 8 },
    { item: 'stick', runs: 1, inputs: { birch_planks: 2 }, output: 4 },
    { item: 'wooden_axe', runs: 2, inputs: { birch_planks: 6, stick: 4 }, output: 2 },
  ]);
  assert.deepEqual(axes({ birch_planks: 2, oak_planks: 6 })[0].inputs, { birch_planks: 2 });
  assert.equal(axes({ oak_planks: 6, stick: 4, wooden_axe: 1 }).length, 1);
  assert.equal(axes({ oak_planks: 7 }), null);
  assert.equal(heldRecipe('wooden_axe', 2, { oak_planks: 8 }, false), null);
  assert.equal(heldRecipe('oak_fence', 6, { birch_planks: 10 }, true), null);
  assert.equal(heldRecipe('oak_fence', 6, { oak_planks: 10 }, true).at(-1).runs, 2);
  assert.equal(heldRecipe('stick', 3, { oak_planks: 2 }, false)[0].output, 4);
  assert.equal(heldRecipe('iron_ingot', 1, {}, true), null);
});

test('a stone pickaxe from nothing makes a table and a wooden pickaxe before mining cobblestone', () => {
  const plan = mc.getDetailedCraftingPlan('stone_pickaxe', 1, {});
  const lines = steps(plan);
  assert.match(plan, /- 3 oak_log/);
  assert.ok(index(lines, /-> 1 crafting_table$/) < index(lines, /-> 1 wooden_pickaxe$/));
  assert.ok(index(lines, /-> 1 wooden_pickaxe$/) < index(lines, /^Mine 3 cobblestone .*wooden_pickaxe/));
  assert.ok(index(lines, /^Mine 3 cobblestone/) < index(lines, /-> 1 stone_pickaxe$/));
});

test('owned tools and stations are not planned again', () => {
  const lines = steps(mc.getDetailedCraftingPlan('stone_pickaxe', 1, { wooden_pickaxe: 1, crafting_table: 1 }));
  assert.equal(index(lines, /wooden_pickaxe$|crafting_table$/), -1);
  assert.notEqual(index(lines, /^Mine 3 cobblestone/), -1);
});

test('smelted items plan the raw item, a furnace and fuel, with tools by tier', () => {
  const lines = steps(mc.getDetailedCraftingPlan('iron_pickaxe', 1, {}));
  assert.ok(index(lines, /-> 1 stone_pickaxe$/) < index(lines, /^Mine 3 raw_iron from iron_ore with a stone_pickaxe/));
  assert.ok(index(lines, /-> 1 furnace$/) < index(lines, /^Smelt 3 raw_iron/));
  assert.ok(index(lines, /^Smelt 3 raw_iron/) < index(lines, /-> 1 iron_pickaxe$/));
  assert.equal(index(lines, /copper/), -1);
  assert.equal(mc.getBlockTool('iron_ore'), 'stone_pickaxe');
  assert.equal(mc.getBlockTool('oak_log'), null);
});

test('hand-gathered and simple crafted items keep the short plan', () => {
  assert.match(mc.getDetailedCraftingPlan('oak_log', 2, {}), /base item, you need to find 2 more/);
  assert.deepEqual(steps(mc.getDetailedCraftingPlan('stick', 4, {})), ['Craft 1 oak_log -> 4 oak_planks', 'Craft 2 oak_planks -> 4 stick']);
});
