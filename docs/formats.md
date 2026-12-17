# File formats

undo-ai always stores and restores every file byte for byte. The format readers only change how a *change* is explained in `status`, `diff`, `report` and the web UI. A file that cannot be read falls back to a plain summary and never breaks a command.

Example lines below are from real runs of undo-ai 1.1.0. Each block shows the `status` line first, then, where it adds information, the `diff` lines.

| Format | Extensions | What is explained |
|---|---|---|
| Excel | `.xlsx`, `.xlsm` | Changed cells, per sheet, with old and new values |
| Word | `.docx`, `.docm` | Paragraph diff of the document text |
| PowerPoint | `.pptx`, `.pptm` | Per-slide text diff |
| OpenDocument | `.odt`, `.ods`, `.odp` | Paragraphs (text), cells (spreadsheet), slides (presentation) |
| CSV / TSV | `.csv`, `.tsv` | Changed cells by row and column name |
| JSON | `.json` | Changed values by JSON path |
| Images | `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp` | Dimensions and file size before and after |
| Jupyter | `.ipynb` | Diff of cell sources only (outputs and metadata are ignored) |
| Everything else | any | Text diff, or "binary" with sizes |

## Excel (.xlsx, .xlsm)

```
  M  budget.xlsx   1 cell changed
        ~ Budget!B1: 1200 -> 1350
```

Each cell is reported as `Sheet!Cell: old -> new`. Formatting-only changes are reported as "formatting/metadata only".

## Word (.docx, .docm)

```
  M  report.docx   +1 -1 paragraphs
```

```
--- a/report.docx
+++ b/report.docx
@@ -1,2 +1,2 @@
 First paragraph.
-Second paragraph.
+Second paragraph, revised.
```

## PowerPoint (.pptx, .pptm)

```
  M  deck.pptx      +1 -1 paragraphs
```

```
## Slide 1
-Intro slide
+Revised slide
```

Slides are headed `## Slide N`.

## OpenDocument (.odt, .ods, .odp)

Text documents (`.odt`) and presentations (`.odp`) are diffed by paragraph, the same way as Word. Presentations get a heading for each slide, `## Slide N: <page name>`.

```
  M  notes.odt      +2 -1 paragraphs
```

```
--- a/notes.odt
+++ b/notes.odt
@@ -1,3 +1,4 @@
 # Title
-hello
+hello world
 tail
+new
```

Spreadsheets (`.ods`) are explained by cell, with the same wording as Excel:

```
  M  sheet.ods      1 cell changed
        ~ Sheet1!B1: 1 -> 5
```

## CSV and TSV (.csv, .tsv)

The delimiter is detected from the file. Changes are shown by row and column name, and the header row is used when present.

```
  M  prices.tsv     1 cell changed
        ~ Row 2, price: 10 -> 12
```

`.csv` files use the same wording, for example `~ Row 2, qty: 5 -> 7`.

## JSON (.json)

Values are shown by JSON path:

```
  M  settings.json  1 value changed
        ~ $.theme: "light" -> "dark"
```

## Images (.png, .jpg, .jpeg, .gif, .webp, .bmp)

Only the header is read. Pixels are not compared.

```
  M  logo.png       image changed: 2x2 -> 4x3 (PNG, 76 B -> 73 B)
```

```
dimensions: 2x2 -> 4x3
file size: 76 B -> 73 B
```

## Jupyter (.ipynb)

Only the source of each cell is compared. Outputs, execution counts and metadata are ignored, so re-running a notebook does not create noise.

```
  M  nb.ipynb       +1 -1 lines
```

```
# [code cell 1]
-x = 1
+x = 2
```

## Other text files

Any other text file gets a unified diff with `+N -M lines` in the summary.

## Limits

- Files larger than `max_file_mb` (default 50 MB) are listed as skipped and never touched by undo.
- Office and OpenDocument files are unzipped in memory with size limits. XML that contains a DTD is rejected, which blocks XML and entity bombs.
- Encrypted or damaged files fall back to a plain summary.
- `export` writes binary changes as "Binary files differ" lines, and `apply` skips them with a warning (see [usage.md](usage.md)).
