import test from 'node:test';
import assert from 'node:assert/strict';
import { Vec3 } from 'vec3';
import { createVision, eyeCamera } from '../src/mindcraft/runtime.js';
import { SessionModel } from '../src/mindcraft/session-model.js';
import { VisionInterpreter } from '../src/vendor/mindcraft/src/agent/vision/vision_interpreter.js';

const jpeg = Buffer.from([0xff, 0xd8, 0xff, 0xe0]);

function agentSeeing(seen, look) {
  const vision = { sendVisionRequest: async (messages, prompt, image) => { seen.push(image); return 'grass and a tree'; } };
  return {
    name: 'Ciel',
    bot: { modes: { pause() {}, unpause() {} }, lookAt: async p => look.push(p), blockAtCursor: () => ({ name: 'oak_log', position: new Vec3(1, 64, 2) }) },
    history: { getHistory: () => [] },
    prompter: { vision_model: new SessionModel(() => ({ model: vision, token: null })),
      promptVision: async (messages, image) => vision.sendVisionRequest(messages, 'describe', image) },
  };
}

test("Mindcraft's !lookAtPosition sees through CIEL's eye: it turns, takes the eye's JPEG and reads it", async () => {
  const seen = [], look = [];
  const eye = { look: async () => ({ jpeg, width: 768, height: 480 }) };
  const vision = new VisionInterpreter(agentSeeing(seen, look), true, eyeCamera(eye));
  const result = await vision.lookAtPosition(1, 64, 2);
  assert.deepEqual(look, [new Vec3(1, 66, 2)]);
  assert.deepEqual(seen, [jpeg]);
  assert.match(result, /Image analysis: "grass and a tree\nBlock at center view: oak_log at \(1, 64, 2\)"/);
});

test('world view centers the requested cell but still reports the actual foreground block', async () => {
  const seen = [], look = [];
  let centered = true;
  const vision = await createVision(agentSeeing(seen, look), { look: async () => ({ jpeg }) }, () => centered);
  const result = await vision.lookAtPosition(-3, 65, 0);
  assert.match(result, /Looking at coordinate -3, 65, 0/);
  assert.match(result, /oak_log at \(1, 64, 2\)/);
  centered = false;
  await vision.lookAtPosition(-3, 65, 0);
  assert.deepEqual(look, [new Vec3(-2.5, 65.5, 0.5), new Vec3(-3, 67, 0)]);
  assert.deepEqual(seen, [jpeg, jpeg]);
  const disabled = await createVision(agentSeeing([], []), null, () => true);
  assert.match(await disabled.lookAtPosition(0, 64, 0), /Vision is disabled/);
});

test('world looks suspend only unstuck and restore it even on camera failure', async () => {
  for (const centered of [true, false, undefined]) {
    const calls = [];
    const agent = agentSeeing([], []);
    agent.bot.modes = { pause: name => calls.push(['pause', name]), unpause: name => calls.push(['resume', name]) };
    const eye = { look: async () => { calls.push('capture'); throw new Error('camera offline'); } };
    const vision = await createVision(agent, eye, () => centered);
    await assert.rejects(vision.lookAtPosition(3, 65, 1), /camera offline/);
    assert.deepEqual(calls, centered === undefined ? ['capture'] : [['pause', 'unstuck'], 'capture', ['resume', 'unstuck']]);
  }
});

test('without an eye the view cannot be taken and the command says so', async () => {
  const vision = new VisionInterpreter(agentSeeing([], []), false, null);
  assert.match(await vision.lookAtPosition(1, 64, 2), /Vision is disabled/);
  await assert.rejects(eyeCamera({ look: async () => ({ error: 'eye_unavailable' }) }).capture(), /Could not see: eye_unavailable/);
});
