// ゲームとワールドの作業場（docs/project/system-redesign-ja.md の「ゲームの作業場」、docs/games/world-api-ja.md）。
// - game/... はゲームの種類で共有（どのワールドでも使う技・事実）。world/... はこのワールドだけ（場所・拠点・出来事）。
// - 正本はテキスト。版はファイルの中身の SHA-256。書き換えは読んだ版を添え、違えば断る（ほかの書き手の上書きを防ぐ）。
// - .jsonl は追記だけもできる（出来事の記録）。
import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';

const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
const KINDS = ['.md', '.jsonl', '.json', '.js'];   // .js は game/skills の技だけ（server.js が検査する）
export const MAX_BYTES = 256 * 1024;
const MAX_DEPTH = 3;
const worldStorage = name => name.toLowerCase().replace(/\.+$/, '') === 'worlds';

export const version = text => createHash('sha256').update(text).digest('hex');

export class Workspace {
  #writes = Promise.resolve();

  constructor({ root, game, world }) {
    this.root = root ? path.resolve(root) : null;
    this.game = game;
    this.world = world;
  }

  get available() { return Boolean(this.root && this.game); }

  // "game/KNOWLEDGE.md" → 実際の場所。範囲の外・知らない拡張子・深すぎる名前は null
  resolve(rel) {
    if (!this.available || typeof rel !== 'string') return null;
    const parts = rel.split('/');
    const [scope, ...rest] = parts;
    if (!rest.length || rest.length > MAX_DEPTH || !rest.every(p => NAME.test(p) && p !== '..' && !p.startsWith('.'))) return null;
    if (!KINDS.includes(path.extname(rest[rest.length - 1]))) return null;
    let base;
    // The worlds directory is private storage, never a game-level workspace path.
    if (scope === 'game' && worldStorage(rest[0])) return null;
    if (scope === 'game') base = path.join(this.root, this.game);
    else if (scope === 'world' && this.world) base = path.join(this.root, this.game, 'worlds', this.world);
    else return null;
    const full = path.resolve(base, ...rest);
    return full.startsWith(base + path.sep) ? full : null;
  }

  async read(rel) {
    const full = this.resolve(rel);
    if (!full) return { error: 'bad_path' };
    try {
      const text = await fs.readFile(full, 'utf8');
      return { path: rel, content: text, version: version(text) };
    } catch (e) {
      if (e.code === 'ENOENT') return { path: rel, content: null, version: null };
      throw e;
    }
  }

  // base_version は読んだときの版（新しく作るときは null）
  write(rel, content, baseVersion) {
    // One writer per workspace. Keep the version check, backup and rename together.
    const pending = this.#writes.then(() => this.#write(rel, content, baseVersion));
    this.#writes = pending.catch(() => {});
    return pending;
  }

  #historyDir(full) {
    return path.join(this.root, this.game, '.skill-history', path.basename(full));
  }

  async skillHistory(rel, wanted) {
    const full = this.resolve(rel);
    if (!full || !/^game[/]skills[/][a-z][a-z0-9_]{2,39}[.]js$/.test(rel)) return { error: 'bad_path' };
    const current = await this.read(rel);
    if (wanted !== null && !/^[a-f0-9]{64}$/.test(wanted)) return { error: 'bad_version' };
    if (wanted !== null && wanted === current.version) return current;
    const dir = this.#historyDir(full);
    if (wanted === null) {
      let versions = [];
      try { versions = await fs.readdir(dir); } catch (e) { if (e.code !== 'ENOENT') throw e; }
      return { path: rel, version: current.version,
        archived: versions.filter(v => /^[a-f0-9]{64}$/.test(v) && v !== current.version).sort() };
    }
    try {
      const content = await fs.readFile(path.join(dir, wanted), 'utf8');
      if (version(content) !== wanted) return { error: 'corrupt_version' };
      return { path: rel, content, version: wanted };
    } catch (e) {
      if (e.code === 'ENOENT') return { error: 'no_version' };
      throw e;
    }
  }

  async #write(rel, content, baseVersion) {
    const full = this.resolve(rel);
    if (!full) return { error: 'bad_path' };
    if (typeof content !== 'string') return { error: 'bad_content' };
    if (Buffer.byteLength(content) > MAX_BYTES) return { error: 'too_large', max_bytes: MAX_BYTES };
    if (rel.endsWith('.json')) {
      try { JSON.parse(content); } catch { return { error: 'bad_json' }; }
    }
    const current = await this.read(rel);
    if ((current.version ?? null) !== (baseVersion ?? null)) return { error: 'conflict', version: current.version };
    if (current.content === content) return { path: rel, version: current.version };
    if (current.version && rel.startsWith('game/skills/') && rel.endsWith('.js')) {
      const dir = this.#historyDir(full);
      await fs.mkdir(dir, { recursive: true });
      // A failed archive must leave the active file untouched.
      const saved = path.join(dir, current.version);
      await fs.writeFile(saved + '.tmp', current.content, 'utf8');
      await fs.rename(saved + '.tmp', saved);
    }
    await fs.mkdir(path.dirname(full), { recursive: true });
    const tmp = `${full}.${process.pid}.tmp`;
    await fs.writeFile(tmp, content, 'utf8');
    await fs.rename(tmp, full);
    return { path: rel, version: version(content) };
  }

  // .jsonl へ1件ずつ足す（追記だけ。版は見ない）
  async append(rel, records) {
    const full = this.resolve(rel);
    if (!full || !rel.endsWith('.jsonl')) return { error: 'bad_path' };
    if (!Array.isArray(records) || !records.length || records.length > 100
        || !records.every(r => r && typeof r === 'object' && !Array.isArray(r))) return { error: 'bad_content' };
    const lines = records.map(r => JSON.stringify(r)).join('\n') + '\n';
    let size = 0;
    try { size = (await fs.stat(full)).size; } catch (e) { if (e.code !== 'ENOENT') throw e; }
    if (size + Buffer.byteLength(lines) > MAX_BYTES) return { error: 'too_large', max_bytes: MAX_BYTES };
    await fs.mkdir(path.dirname(full), { recursive: true });
    await fs.appendFile(full, lines, 'utf8');
    return { path: rel, appended: records.length };
  }

  // 作業場のファイルの一覧（範囲ごと）
  async list() {
    if (!this.available) return { error: 'unavailable' };
    const walk = async (dir, prefix, depth) => {
      let entries = [];
      try { entries = await fs.readdir(dir, { withFileTypes: true }); } catch (e) { if (e.code === 'ENOENT') return []; throw e; }
      const out = [];
      for (const e of entries) {
        if (e.name.startsWith('.')) continue;
        if (e.isDirectory()) {
          if (prefix === 'game' && depth === 0 && worldStorage(e.name)) continue;   // ワールドの分は world/ で出す
          if (depth < MAX_DEPTH - 1) out.push(...await walk(path.join(dir, e.name), `${prefix}/${e.name}`, depth + 1));
        } else if (KINDS.includes(path.extname(e.name))) {
          const st = await fs.stat(path.join(dir, e.name));
          out.push({ path: `${prefix}/${e.name}`, bytes: st.size });
        }
      }
      return out;
    };
    const game = await walk(path.join(this.root, this.game), 'game', 0);
    const world = this.world ? await walk(path.join(this.root, this.game, 'worlds', this.world), 'world', 0) : [];
    return { game: this.game, world: this.world, files: [...game, ...world] };
  }
}
