# undo-ai

**An undo button for AI that edits your files.** Word, Excel, a whole folder, not just code.

AI agents and "chat with your files" tools change things fast. `undo-ai` takes a snapshot before they run,
tells you in plain words what changed afterwards, and puts everything back with one command.

```
npx github:atg06/undo-ai snapshot ./my-folder --note "before the AI"
# ... let the AI work ...
npx github:atg06/undo-ai diff ./my-folder
npx github:atg06/undo-ai restore ./my-folder          # shows what it would do
npx github:atg06/undo-ai restore ./my-folder --yes    # does it
```

Example `diff` output:

```
Since 20261203T191251Z-85af "before the AI":
Changed (2):
  ~ notes.md  4.1 KB -> 5.0 KB  (+12 / -3 lines)
  ~ budget.xlsx  18.2 KB -> 18.4 KB  [see cells/paragraphs: npx github:atg06/excel-explain]
New (1):
  + summary.txt  900 B
Moved or renamed (1):
  > report.docx -> old/report.docx
```

## Install
**Install only from this GitHub repository.** We have no npm account, so `undo-ai` is not on npm. A package with the same name there is not ours; do not use `npx undo-ai` or `npm install undo-ai`. Install from GitHub (needs Node.js 18+ and git):

```
npm install -g github:atg06/undo-ai
```

Then run `undo-ai ...`. To try it once without installing: `npx github:atg06/undo-ai ...`

## What it does
- **Snapshots** are stored inside the folder in `.undo-ai/`. Identical files are stored once, so many snapshots stay small.
- **Plain diff:** changed, new, deleted and moved files, with line counts for text files.
- **Safe restore:** nothing changes without `--yes`. Before restoring it takes a safety snapshot, so a restore can be undone too.
- `--only <path>` restores one file or folder; `--from <id>` picks an older snapshot (`undo-ai list`).
- `diff` and `restore` use your newest snapshot. The automatic safety snapshots a restore makes are marked `(auto)` in `undo-ai list` and are only used when you pass `--from`, so running `restore` twice never brings the AI's changes back.
- `.undoignore` skips files (one pattern per line, like `cache/` or `*.tmp`). `.git` and `node_modules` are always skipped.
- Files over 200 MB are skipped and listed (`--max-mb` to change). `--json` for scripts, `--version` to print the version.
- No dependencies, no network, no account. Windows, macOS and Linux, Node.js 18+.

## Limits (honest)
- It sees *files*, not what is inside them: for cell-by-cell Excel or paragraph-by-paragraph Word changes use [excel-explain](https://github.com/atg06/excel-explain).
- Snapshots live next to your files. They are not a backup: if the disk dies, they die with it.

## Türkçe
Yapay zekâ dosyalarınızı (Word, Excel, klasörler) değiştirmeden önce `undo-ai snapshot` ile durumu kaydedin.
Sonra `undo-ai diff` neyin değiştiğini sade bir dille gösterir, `undo-ai restore --yes` her şeyi geri koyar.
`--yes` olmadan hiçbir şey değişmez; geri yüklemeden önce de otomatik bir kayıt alınır, yani geri yükleme de geri alınabilir.

## License
MIT
