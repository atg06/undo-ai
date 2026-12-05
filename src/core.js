// undo-ai core: content-addressed snapshots of a folder, plain diffs, safe restore. No dependencies.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

export const STORE = '.undo-ai';
const ALWAYS_SKIP = new Set([STORE, '.git', 'node_modules']);

export function globToRe(g) {
  const s = g.trim().replace(/\\/g, '/').replace(/\/$/, '');
  const re = s.replace(/[.+^${}()|[\]]/g, '\\$&').replace(/\*\*/g, '\u0000').replace(/\*/g, '[^/]*').replace(/\?/g, '[^/]').replace(/\u0000/g, '.*');
  return new RegExp(s.includes('/') ? '^' + re + '(/.*)?$' : '(^|/)' + re + '(/.*)?$');
}
export function loadIgnore(root) {
  try { return fs.readFileSync(path.join(root, '.undoignore'), 'utf8').split(/\r?\n/).filter((l) => l.trim() && !l.startsWith('#')).map(globToRe); } catch { return []; }
}
const sha = (buf) => crypto.createHash('sha256').update(buf).digest('hex');

export function scan(root, { maxBytes = 200 * 1048576, ignore = loadIgnore(root) } = {}) {
  const files = {}, skipped = [];
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (ALWAYS_SKIP.has(e.name)) continue;
      const abs = path.join(dir, e.name), rel = path.relative(root, abs).split(path.sep).join('/');
      if (ignore.some((re) => re.test(rel))) continue;
      if (e.isSymbolicLink()) { skipped.push({ rel, why: 'link' }); continue; }
      if (e.isDirectory()) { walk(abs); continue; }
      if (!e.isFile()) continue;
      const st = fs.statSync(abs);
      if (st.size > maxBytes) { skipped.push({ rel, why: 'too-big', size: st.size }); continue; }
      files[rel] = { size: st.size, hash: sha(fs.readFileSync(abs)) };
    }
  };
  walk(root);
  return { files, skipped };
}

const storeDir = (root) => path.join(root, STORE);
const objPath = (root, h) => path.join(storeDir(root), 'objects', h.slice(0, 2), h);

export function snapshot(root, { note = '', now = new Date(), auto = false, ...opt } = {}) {
  const { files, skipped } = scan(root, opt);
  let added = 0;
  for (const [rel, f] of Object.entries(files)) {
    const o = objPath(root, f.hash);
    if (!fs.existsSync(o)) { fs.mkdirSync(path.dirname(o), { recursive: true }); fs.copyFileSync(path.join(root, rel), o); added++; }
  }
  const id = now.toISOString().replace(/[-:]/g, '').replace(/\.(\d+)Z$/, '$1Z') + '-' + crypto.randomBytes(2).toString('hex');
  const man = { id, time: now.toISOString(), note: String(note).slice(0, 200), files, skipped, ...(auto ? { auto: true } : {}) };
  fs.mkdirSync(path.join(storeDir(root), 'snapshots'), { recursive: true });
  fs.writeFileSync(path.join(storeDir(root), 'snapshots', id + '.json'), JSON.stringify(man));
  return { id, count: Object.keys(files).length, newObjects: added, skipped };
}

export function list(root) {
  const d = path.join(storeDir(root), 'snapshots');
  if (!fs.existsSync(d)) return [];
  return fs.readdirSync(d).filter((f) => f.endsWith('.json')).sort().map((f) => { const m = JSON.parse(fs.readFileSync(path.join(d, f), 'utf8')); return { id: m.id, time: m.time, note: m.note, count: Object.keys(m.files).length, auto: !!m.auto || /^automatic:/.test(m.note || '') }; });
}
export function load(root, id) {
  const all = list(root); if (!all.length) return null;
  // default: the newest snapshot the user took; safety snapshots made by a restore are only used when asked for by id,
  // otherwise a second restore would bring back the very changes the first one undid
  const mine = all.filter((s) => !s.auto);
  const pick = id ? all.filter((s) => s.id === id || s.id.startsWith(id)) : [(mine.length ? mine : all).at(-1)];
  if (pick.length !== 1) return null;
  return JSON.parse(fs.readFileSync(path.join(storeDir(root), 'snapshots', pick[0].id + '.json'), 'utf8'));
}

const TEXT = /\.(txt|md|csv|tsv|json|ya?ml|xml|html?|css|js|mjs|ts|py|java|c|h|cpp|cs|go|rs|rb|php|sh|ps1|bat|ini|toml|sql|log|tex|srt)$/i;
const OFFICE = /\.(docx|xlsx|pptx|odt|ods)$/i;
function lineDelta(a, b) {   // rough added/removed line counts (multiset compare), good enough for a human summary
  const count = (s) => { const m = new Map(); for (const l of s.split(/\r?\n/)) m.set(l, (m.get(l) || 0) + 1); return m; };
  const A = count(a), B = count(b); let plus = 0, minus = 0;
  for (const [l, n] of B) plus += Math.max(0, n - (A.get(l) || 0));
  for (const [l, n] of A) minus += Math.max(0, n - (B.get(l) || 0));
  return { plus, minus };
}
export function diff(root, man, cur = scan(root).files) {
  const before = man.files, added = [], removed = [], changed = [];
  const skippedThen = new Set((man.skipped || []).map((s) => s.rel));   // too big or a link at snapshot time: not new, and never removed by a restore
  for (const rel of Object.keys(cur)) if (!(rel in before) && !skippedThen.has(rel)) added.push({ rel, size: cur[rel].size });
  for (const rel of Object.keys(before)) {
    if (!(rel in cur)) { removed.push({ rel, size: before[rel].size }); continue; }
    if (cur[rel].hash === before[rel].hash) continue;
    const c = { rel, before: before[rel].size, after: cur[rel].size };
    if (TEXT.test(rel) && cur[rel].size < 5e6) { try { Object.assign(c, lineDelta(fs.readFileSync(objPath(root, before[rel].hash), 'utf8'), fs.readFileSync(path.join(root, rel), 'utf8'))); } catch {} }
    if (OFFICE.test(rel)) c.hint = 'office';
    changed.push(c);
  }
  // a removed + added pair with the same content is a rename / move
  const moved = [];
  for (const a of [...added]) { const r = removed.find((x) => before[x.rel].hash === cur[a.rel].hash); if (r) { moved.push({ from: r.rel, to: a.rel }); added.splice(added.indexOf(a), 1); removed.splice(removed.indexOf(r), 1); } }
  return { added, removed, changed, moved };
}

export function restore(root, man, { yes = false, only = null, cur = scan(root).files } = {}) {
  const d = diff(root, man, cur);
  if (only) only = only.replace(/\\/g, '/').replace(/^(\.\/)+/, '').replace(/\/+$/, '');   // accept ./sub/ and sub\file on Windows
  const inScope = (rel) => !only || rel === only || rel.startsWith(only + '/');
  const plan = {
    write: [...d.changed.map((x) => x.rel), ...d.removed.map((x) => x.rel), ...d.moved.map((m) => m.from)].filter(inScope),
    remove: [...d.added.map((x) => x.rel), ...d.moved.map((m) => m.to)].filter(inScope)
  };
  if (!yes) return { dryRun: true, plan };
  // check everything before changing anything: a damaged or edited snapshot must not write outside the folder or stop halfway
  const inside = (rel) => { const p = path.relative(root, path.resolve(root, rel)); return p && !p.startsWith('..') && !path.isAbsolute(p); };
  for (const rel of [...plan.write, ...plan.remove]) if (!inside(rel)) throw new Error(`Snapshot ${man.id} points outside the folder (${rel}); nothing was restored.`);
  for (const rel of plan.write) { const h = man.files[rel].hash; if (!/^[0-9a-f]{64}$/.test(h) || !fs.existsSync(objPath(root, h))) throw new Error(`Snapshot ${man.id}: the saved copy of ${rel} is missing; nothing was restored.`); }
  const safety = snapshot(root, { note: 'automatic: before restore to ' + man.id, auto: true });   // so a restore can be undone too
  for (const rel of plan.write) { const dst = path.join(root, rel); fs.mkdirSync(path.dirname(dst), { recursive: true }); fs.copyFileSync(objPath(root, man.files[rel].hash), dst); }
  for (const rel of plan.remove) fs.rmSync(path.join(root, rel), { force: true });
  return { dryRun: false, plan, safety: safety.id };
}

export function humanSize(n) { return n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KB' : (n / 1048576).toFixed(1) + ' MB'; }
