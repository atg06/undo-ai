#!/usr/bin/env node
// undo-ai: an undo button for AI tools that edit your files. Snapshot before, see what changed after, restore.
import path from 'node:path';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import { snapshot, list, load, diff, restore, humanSize } from '../src/core.js';

const argv = process.argv.slice(2), flags = new Set(argv.filter((a) => a.startsWith('--')));
const val = (k) => { const i = argv.indexOf(k); return i >= 0 ? argv[i + 1] : null; };
const pos = argv.filter((a, i) => !a.startsWith('--') && !['--note', '--from', '--only', '--max-mb'].includes(argv[i - 1]));
const [cmd, dirArg = '.'] = pos, root = path.resolve(dirArg), json = flags.has('--json');
const out = (o, text) => console.log(json ? JSON.stringify(o, null, 2) : text);
const die = (m) => { console.error(m); process.exit(1); };
if (cmd && cmd !== 'help' && !fs.existsSync(root)) die('Folder not found: ' + root);

function showDiff(d) {
  const L = [];
  if (!d.added.length && !d.removed.length && !d.changed.length && !d.moved.length) return 'Nothing changed since the snapshot.';
  if (d.changed.length) { L.push(`Changed (${d.changed.length}):`); for (const c of d.changed) L.push(`  ~ ${c.rel}  ${humanSize(c.before)} -> ${humanSize(c.after)}` + (c.plus != null ? `  (+${c.plus} / -${c.minus} lines)` : '') + (c.hint === 'office' ? '  [see cells/paragraphs: npx github:atg06/excel-explain]' : '')); }
  if (d.added.length) { L.push(`New (${d.added.length}):`); for (const a of d.added) L.push(`  + ${a.rel}  ${humanSize(a.size)}`); }
  if (d.removed.length) { L.push(`Deleted (${d.removed.length}):`); for (const r of d.removed) L.push(`  - ${r.rel}  ${humanSize(r.size)}`); }
  if (d.moved.length) { L.push(`Moved or renamed (${d.moved.length}):`); for (const m of d.moved) L.push(`  > ${m.from} -> ${m.to}`); }
  return L.join('\n');
}

if (flags.has('--version') || cmd === 'version') { console.log(createRequire(import.meta.url)('../package.json').version); process.exit(0); }
const maxMb = +(val('--max-mb') || 200);
switch (cmd) {
  case 'snapshot': { const r = snapshot(root, { note: val('--note') || '', maxBytes: maxMb * 1048576 }); out(r, `Snapshot ${r.id}: ${r.count} files saved.` + (r.skipped.length ? ` Skipped ${r.skipped.length} (too big or links; see --json).` : '')); break; }
  case 'list': { const l = list(root); out(l, l.length ? l.map((s) => `${s.id}${s.auto ? ' (auto)' : ''}  ${new Date(s.time).toLocaleString()}  ${s.count} files${s.note ? '  "' + s.note + '"' : ''}`).join('\n') : 'No snapshots yet. Run: undo-ai snapshot ' + dirArg); break; }
  case 'diff': { const m = load(root, val('--from')); if (!m) die('No such snapshot. See: undo-ai list ' + dirArg); const d = diff(root, m); out(d, `Since ${m.id}${m.note ? ' "' + m.note + '"' : ''}:\n` + showDiff(d)); break; }
  case 'restore': {
    const m = load(root, val('--from')); if (!m) die('No such snapshot. See: undo-ai list ' + dirArg);
    const r = restore(root, m, { yes: flags.has('--yes'), only: val('--only') });
    if (r.dryRun) out(r, `Restore to ${m.id} would:\n  put back ${r.plan.write.length} file(s): ${r.plan.write.slice(0, 10).join(', ') || '-'}\n  remove ${r.plan.remove.length} new file(s): ${r.plan.remove.slice(0, 10).join(', ') || '-'}\n\nNothing was changed. Add --yes to do it (a safety snapshot is taken first, so this can be undone too).`);
    else out(r, `Restored to ${m.id}. Undo this restore with: undo-ai restore ${dirArg} --from ${r.safety} --yes`);
    break;
  }
  default:
    if (cmd && cmd !== 'help') { console.error(`Unknown command: ${cmd}. Run: undo-ai help`); process.exitCode = 1; break; }
    console.log(`undo-ai - undo button for AI that edits your files

  undo-ai snapshot [folder] [--note "before ChatGPT"]   save the current state
  undo-ai list     [folder]                             your snapshots
  undo-ai diff     [folder] [--from <id>]               what changed since then
  undo-ai restore  [folder] [--from <id>] [--only <path>] [--yes]

Never changes anything without --yes. Ignore files with a .undoignore (one pattern per line).
Options: --json  --max-mb 200  --version`);
}
