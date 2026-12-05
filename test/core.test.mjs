import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { snapshot, list, load, diff, restore, globToRe, scan } from '../src/core.js';

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'undo-'));
const w = (r, f, s) => { fs.mkdirSync(path.dirname(path.join(r, f)), { recursive: true }); fs.writeFileSync(path.join(r, f), s); };

test('snapshot, diff, restore round trip, and the restore itself is undoable', () => {
  const r = tmp(); w(r, 'a.txt', 'one\ntwo\n'); w(r, 'sub/b.csv', 'x,y\n'); w(r, 'gone.txt', 'bye');
  const s = snapshot(r, { note: 'before' }); assert.equal(s.count, 3);
  w(r, 'a.txt', 'one\nTWO\nthree\n'); w(r, 'new.txt', 'hi'); fs.rmSync(path.join(r, 'gone.txt'));
  const d = diff(r, load(r));
  assert.deepEqual(d.changed.map((c) => c.rel), ['a.txt']); assert.equal(d.changed[0].plus, 2); assert.equal(d.changed[0].minus, 1);
  assert.deepEqual(d.added.map((x) => x.rel), ['new.txt']); assert.deepEqual(d.removed.map((x) => x.rel), ['gone.txt']);
  const dry = restore(r, load(r, s.id)); assert.equal(dry.dryRun, true); assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), 'one\nTWO\nthree\n');
  const done = restore(r, load(r, s.id), { yes: true });
  assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), 'one\ntwo\n'); assert.ok(fs.existsSync(path.join(r, 'gone.txt'))); assert.ok(!fs.existsSync(path.join(r, 'new.txt')));
  restore(r, load(r, done.safety), { yes: true });   // undo the undo
  assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), 'one\nTWO\nthree\n'); assert.ok(fs.existsSync(path.join(r, 'new.txt')));
  assert.equal(list(r).length, 3);
});
test('moves are reported as moves, --only limits a restore', () => {
  const r = tmp(); w(r, 'report.docx', 'binary-ish'); w(r, 'keep.txt', '1'); snapshot(r);
  fs.renameSync(path.join(r, 'report.docx'), path.join(r, 'old-report.docx')); w(r, 'keep.txt', '2');
  const d = diff(r, load(r)); assert.deepEqual(d.moved, [{ from: 'report.docx', to: 'old-report.docx' }]); assert.equal(d.added.length, 0);
  restore(r, load(r), { yes: true, only: 'keep.txt' });
  assert.equal(fs.readFileSync(path.join(r, 'keep.txt'), 'utf8'), '1'); assert.ok(fs.existsSync(path.join(r, 'old-report.docx')));
});
test('identical files are stored once; .undoignore and the store itself are skipped', () => {
  const r = tmp(); w(r, 'a.bin', 'same'); w(r, 'b.bin', 'same'); w(r, 'cache/x.tmp', 'z'); w(r, '.undoignore', 'cache/\n*.log\n'); w(r, 'run.log', 'l');
  const s = snapshot(r); assert.equal(s.newObjects, 2);   // 'same' once + .undoignore
  assert.deepEqual(Object.keys(scan(r).files).sort(), ['.undoignore', 'a.bin', 'b.bin']);
  assert.ok(globToRe('*.log').test('deep/run.log')); assert.ok(!globToRe('*.log').test('log.txt'));
});
test('too-big files are skipped and reported, not copied', () => {
  const r = tmp(); w(r, 'big.iso', Buffer.alloc(2048)); w(r, 'small.txt', 's');
  const s = snapshot(r, { maxBytes: 1024 }); assert.equal(s.count, 1); assert.equal(s.skipped[0].rel, 'big.iso');
});
test('a file skipped as too big at snapshot time is not called new and never deleted by restore', () => {
  const r = tmp(); w(r, 'big.iso', Buffer.alloc(2048)); w(r, 'a.txt', '1'); snapshot(r, { maxBytes: 1024 });
  w(r, 'a.txt', '2');
  assert.deepEqual(diff(r, load(r)).added, []);
  const done = restore(r, load(r), { yes: true });
  assert.deepEqual(done.plan.remove, []); assert.ok(fs.existsSync(path.join(r, 'big.iso'))); assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), '1');
});
test('--only accepts ./ and Windows backslashes', () => {
  const r = tmp(); w(r, 'sub/b.csv', 'x'); w(r, 'c.txt', 'c'); snapshot(r); w(r, 'sub/b.csv', 'y'); w(r, 'c.txt', 'd');
  assert.deepEqual(restore(r, load(r), { only: 'sub\\b.csv' }).plan.write, ['sub/b.csv']);
  assert.deepEqual(restore(r, load(r), { only: './sub/' }).plan.write, ['sub/b.csv']);
});
test('restore refuses a snapshot that points outside the folder or at a missing object, before changing anything', () => {
  const r = tmp(); w(r, 'a.txt', '1'); const s = snapshot(r); w(r, 'a.txt', '2');
  const file = path.join(r, '.undo-ai', 'snapshots', s.id + '.json'), man = JSON.parse(fs.readFileSync(file, 'utf8'));
  const bad = { ...man, files: { ...man.files, '../outside.txt': man.files['a.txt'] } };
  assert.throws(() => restore(r, bad, { yes: true }), /outside/); assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), '2');
  assert.ok(!fs.existsSync(path.join(r, '..', 'outside.txt')));
  const gone = { ...man, files: { 'a.txt': { ...man.files['a.txt'], hash: 'f'.repeat(64) } } };
  assert.throws(() => restore(r, gone, { yes: true }), /missing/); assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), '2');
});
test('after a restore, the default snapshot is still the one the user took, not the automatic safety one', () => {
  const r = tmp(); w(r, 'a.txt', 'original'); const s = snapshot(r, { note: 'mine' });
  w(r, 'a.txt', 'ai edit 1'); const done = restore(r, load(r), { yes: true });
  assert.equal(load(r).id, s.id); assert.ok(list(r).find((x) => x.id === done.safety).auto);
  w(r, 'a.txt', 'ai edit 2'); restore(r, load(r), { yes: true });   // a second restore must go back to the original again
  assert.equal(fs.readFileSync(path.join(r, 'a.txt'), 'utf8'), 'original');
  assert.equal(load(r, done.safety).id, done.safety);   // still reachable by id
});
