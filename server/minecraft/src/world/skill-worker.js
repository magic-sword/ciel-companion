// 技のスクリプトを動かす別スレッド（src/world/skills.js が作り、終われば捨てる）。
// SES の Compartment の中で動かす。使えるのは下の api だけで、ファイル・ネットワーク・プロセス・import は無い。
// 体への操作はすべて親スレッドへの頼みになり、親が世界APIと同じ検査を通して動かす。
import 'ses';
import { parentPort, workerData } from 'node:worker_threads';

lockdown({ errorTaming: 'unsafe', stackFiltering: 'verbose', consoleTaming: 'unsafe', localeTaming: 'unsafe' });

let next = 0;
const pending = new Map();
parentPort.on('message', m => {
  const done = pending.get(m.reply);
  if (done) { pending.delete(m.reply); done(m.value); }
});
const call = (fn, args) => new Promise(resolve => {
  const id = ++next;
  pending.set(id, resolve);
  parentPort.postMessage({ call: fn, id, args });
});
const text = x => (typeof x === 'string' ? x : JSON.stringify(x));

const api = harden({
  act: (name, ...args) => call('act', [String(name), args]),
  observe: () => call('observe', []),
  check: (predicate, args = {}) => call('check', [String(predicate), args]),
  place: name => call('place', [String(name)]),
  sleep: ms => new Promise(r => setTimeout(r, Math.min(Math.max(Number(ms) || 0, 0), 30_000))),
  log: (...xs) => parentPort.postMessage({ log: xs.map(text).join(' ').slice(0, 300) }),
});

// スクリプトの何行目か（Compartment の中の行番号は、書いた文の行番号と同じ）
function line(e) {
  const m = String(e?.stack ?? '').match(/<anonymous>:(\d+):\d+/) ?? String(e?.stack ?? '').match(/eval.*?:(\d+):\d+/);
  return m ? Number(m[1]) : null;
}

try {
  const c = new Compartment({ ...api, Math, Date });
  const main = c.evaluate(`${workerData.code}\n;typeof main === 'function' ? main : undefined`);
  if (typeof main !== 'function') throw new Error('main が無い。async function main(args) { ... } を書く');
  const result = await main(harden(JSON.parse(JSON.stringify(workerData.args ?? {}))));
  let out = null;
  try { out = result === undefined ? null : JSON.parse(JSON.stringify(result)); } catch { out = String(result); }
  parentPort.postMessage({ done: true, ok: true, result: out });
} catch (e) {
  parentPort.postMessage({ done: true, ok: false, error_kind: 'exception', error: String(e?.message ?? e).slice(0, 500), line: line(e) });
}
