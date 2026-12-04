// 作業場の技のスクリプト（docs/games/world-api-ja.md の「技のスクリプト」）。
// - 技は game/skills/<名前>.js。頭に `// when: 使う場面` と `// args: 引数の名前, ...` を書き、`async function main(args)` を持つ。
// - 動かすときは別スレッド（skill-worker.js）の SES の Compartment の中。使えるのは act・observe・check・place・sleep・log だけ。
// - 時間・操作の数・ログに上限を持つ。止める（/stop、次の操作）と、スレッドごと捨てる。
import { Worker } from 'node:worker_threads';
import vm from 'node:vm';

export const SKILL_NAME = /^[a-z][a-z0-9_]{2,39}$/;
export const MAX_SKILL_BYTES = 16 * 1024;
export const LIMITS = { ms: 180_000, acts: 200, logs: 40 };

// 頭の行から使う場面と引数を読む
export function skillInfo(code) {
  const when = code.match(/^\/\/[ \t]*when:[ \t]*(.+)$/m)?.[1]?.trim() ?? '';
  const args = (code.match(/^\/\/[ \t]*args:[ \t]*(.*)$/m)?.[1] ?? '').split(',').map(x => x.trim()).filter(Boolean);
  return { when, args };
}

// 書くときの検査（動かさずに文法だけ見る）。問題が無ければ null
export function lintSkill(code) {
  if (typeof code !== 'string' || !code.trim()) return 'empty';
  if (Buffer.byteLength(code) > MAX_SKILL_BYTES) return `too_large（${MAX_SKILL_BYTES}バイトまで）`;
  if (!/async\s+function\s+main\s*\(/.test(code)) return 'async function main(args) が無い';
  if (/\bimport\s*\(|\brequire\s*\(|^\s*import\s/m.test(code)) return 'import・require は使えない';
  try {
    new vm.Script(code, { filename: 'skill.js' });
  } catch (e) {
    const at = String(e.stack ?? '').match(/skill\.js:(\d+)/)?.[1];
    return `文法の誤り${at ? `（${at}行目）` : ''}：${e.message}`;
  }
  return null;
}

// host: act(name, args) → {ok, output|error}、observe()、check(predicate, args)、place(name)
// 戻り値：{ done: Promise<{ok, result|error, line, logs, acts, seconds}>, cancel(reason) }
export function runSkill(code, args, host, limits = LIMITS) {
  const started = Date.now();
  const logs = [];
  let acts = 0;
  let settle;
  const done = new Promise(r => { settle = r; });
  const worker = new Worker(new URL('./skill-worker.js', import.meta.url), {
    workerData: { code, args }, env: {}, stdout: true, stderr: true,
    resourceLimits: { maxOldGenerationSizeMb: 64, maxYoungGenerationSizeMb: 16 },
  });
  let over = false;
  const finish = (r) => {
    if (over) return;
    over = true;
    clearTimeout(timer);
    void worker.terminate();
    settle({ ...r, logs, acts, seconds: Math.round((Date.now() - started) / 100) / 10 });
  };
  const timer = setTimeout(() => finish({ ok: false, error: `時間切れ（${limits.ms / 1000}秒）` }), limits.ms);
  worker.on('message', async m => {
    if (m.log !== undefined) { if (logs.length < limits.logs) logs.push(m.log); return; }
    if (m.done) { finish(m); return; }
    if (!m.call) return;
    let value;
    try {
      if (m.call === 'act') {
        if (++acts > limits.acts) { finish({ ok: false, error: `操作の数が上限（${limits.acts}）を超えた` }); return; }
        value = await host.act(m.args[0], m.args[1]);
      } else if (m.call === 'observe') value = await host.observe();
      else if (m.call === 'check') value = await host.check(m.args[0], m.args[1]);
      else if (m.call === 'place') value = await host.place(m.args[0]);
      else value = { ok: false, error: 'unknown_call' };
    } catch (e) {
      value = { ok: false, error: String(e?.message ?? e).slice(0, 200) };
    }
    if (!over) worker.postMessage({ reply: m.id, value: value === undefined ? null : JSON.parse(JSON.stringify(value)) });
  });
  worker.on('error', e => finish({ ok: false, error: String(e?.message ?? e).slice(0, 500) }));
  worker.on('exit', () => finish({ ok: false, error: '止まった' }));
  return { done, cancel: (reason = '止めた') => finish({ ok: false, error: reason, cancelled: true }) };
}
