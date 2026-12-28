// Read-only instrumentation of the real Runner; no alternate movement logic.
import { writeFileSync, renameSync } from 'node:fs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { MindcraftRunner as Runner } from '../src/mindcraft/runtime.js';
// Only the dedicated play runner requests captures. Use the bot's existing
// first-person camera, never the host desktop. Skip ticks while it is busy.
let capturing = false;
async function sampleView(eye) {
  if (capturing || !eye) return;
  capturing = true;
  try {
    const until = Number(await readFile('/app/benchmark-data/view-until', 'utf8'));
    if (!Number.isSafeInteger(until) || until <= Date.now() || until > Date.now() + 3600000) return;
    const folder = `/app/benchmark-data/view-${until}`;
    await mkdir(folder, { recursive: true });
    const frame = await eye.look();
    if (frame.jpeg && Date.now() <= until)
      await writeFile(`${folder}/${Date.now()}.jpg`, frame.jpeg, { flag: 'wx' });
    else if (frame.error) console.warn('benchmark camera:', frame.error);
  } catch (e) {
    if (e.code !== 'ENOENT') console.warn('benchmark camera:', e.code);
  } finally { capturing = false; }
}

const attach = Runner.prototype.attach;
Runner.prototype.attach = function (bot) {
  attach.call(this, bot);
  clearInterval(this.benchmarkObserver);
  clearInterval(this.benchmarkCamera);
  if (!bot) return;
  this.benchmarkCamera = setInterval(() => sampleView(this.eye), 1000);
  this.benchmarkObserver = setInterval(() => {
    if (!bot.entity) return;
    const target = bot.players.Bench_Owner?.entity;
    const state = { t: Date.now() / 1000, body: this.snapshot(),
      motion:{position:bot.entity.position,velocity:bot.entity.velocity,onGround:bot.entity.onGround,controls:bot.controlState,
        physics_enabled:bot.physicsEnabled,target_dig:bot.targetDigBlock?{name:bot.targetDigBlock.name,position:bot.targetDigBlock.position}:null,
        moving:bot.pathfinder.isMoving(),mining:bot.pathfinder.isMining(),building:bot.pathfinder.isBuilding()},
      target_entity_known: Boolean(target && bot.entities[target.id]),
      target_entity_position: target?.position ?? null,
      references: bot.pointing?.latest(bot) ?? null };
    writeFileSync('/app/benchmark-data/body-state.tmp', JSON.stringify(state));
    renameSync('/app/benchmark-data/body-state.tmp', '/app/benchmark-data/body-state.json');
  }, 200);
};
await import('../src/main.js');
