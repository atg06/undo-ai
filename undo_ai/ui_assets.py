"""OZ-012: embedded front end for ``undo-ai ui`` (no CDN, no inline script or style; the three
parts are served as separate files so the strict Content-Security-Policy holds)."""

INDEX_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>undo-ai</title>
<link rel="stylesheet" href="/app.css">
</head>
<body>
<header class="top">
  <div class="brand"><span class="logo" aria-hidden="true">&#8630;</span><h1>undo-ai</h1><span id="project" class="project"></span></div>
  <div class="actions">
    <button id="btn-snap" class="btn" type="button">Snapshot</button>
    <button id="btn-redo" class="btn" type="button" disabled>Redo</button>
    <button id="btn-refresh" class="btn ghost" type="button" aria-label="Refresh">Refresh</button>
  </div>
</header>
<main class="layout">
  <aside class="timeline" aria-label="Checkpoints">
    <h2>Checkpoints</h2>
    <div id="cp-list" class="cp-list"></div>
  </aside>
  <section class="detail">
    <div class="bar">
      <div id="range" class="range"></div>
      <div class="bar-actions">
        <select id="mode" class="sel" aria-label="Comparison" hidden>
          <option value="changed">What this checkpoint changed</option>
          <option value="since">Changes since this checkpoint</option>
        </select>
        <button id="btn-restore-cp" class="btn danger" type="button" hidden>Restore to this checkpoint</button>
      </div>
    </div>
    <div class="files-pane">
      <div class="filters">
        <input id="file-filter" class="inp" type="search" placeholder="Filter files..." autocomplete="off" aria-label="Filter files">
        <select id="kind-filter" class="sel" aria-label="Kind">
          <option value="">All</option>
          <option value="A">Added</option>
          <option value="M">Modified</option>
          <option value="D">Deleted</option>
          <option value="T">Mode</option>
        </select>
        <span id="file-count" class="count"></span>
      </div>
      <div id="file-list" class="file-list"></div>
    </div>
    <div class="diff-pane">
      <div class="diff-head">
        <div class="diff-title"><span id="diff-path" class="path"></span><span id="diff-summary" class="summary"></span></div>
        <div class="diff-tools">
          <input id="diff-filter" class="inp small" type="search" placeholder="Search in diff..." autocomplete="off" aria-label="Search in diff" hidden>
          <button id="btn-restore-file" class="btn danger" type="button" hidden>Undo this file</button>
        </div>
      </div>
      <div id="diff" class="diff"></div>
    </div>
  </section>
</main>
<div id="modal" class="modal" hidden>
  <div class="dialog" role="dialog" aria-modal="true" aria-labelledby="modal-title">
    <h3 id="modal-title"></h3>
    <p id="modal-intro" class="intro"></p>
    <input id="modal-input" class="inp" type="text" maxlength="200" hidden autocomplete="off" aria-label="Label">
    <div id="modal-body" class="modal-body"></div>
    <div class="dialog-actions">
      <button id="modal-cancel" class="btn ghost" type="button">Cancel</button>
      <button id="modal-apply" class="btn primary" type="button" disabled>Apply</button>
    </div>
  </div>
</div>
<div id="toast" class="toast" role="status" aria-live="polite" hidden></div>
<noscript>This page needs JavaScript.</noscript>
<script src="/app.js"></script>
</body>
</html>
'''

APP_CSS = r''':root{
  --bg:#f6f7f9;--panel:#ffffff;--panel2:#f0f2f5;--text:#1b2230;--mute:#667085;--line:#e1e5ec;
  --accent:#3b6cf6;--accent-fg:#ffffff;--add:#12804a;--addbg:#e4f6ec;--del:#c62d3b;--delbg:#fdeaec;
  --mod:#a46a00;--modbg:#fff3d6;--hunk:#5b52d6;--hunkbg:#eeecff;--danger:#c62d3b;--shadow:0 10px 40px rgba(16,24,40,.18);
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
}
@media (prefers-color-scheme:dark){
  :root{
    --bg:#0f131a;--panel:#161b24;--panel2:#1d2430;--text:#e6e9ef;--mute:#8b95a7;--line:#262e3b;
    --accent:#6b8cff;--accent-fg:#0b0f16;--add:#4cd68a;--addbg:#12301f;--del:#ff7b86;--delbg:#3a1a1f;
    --mod:#f0b84a;--modbg:#33280f;--hunk:#a49cff;--hunkbg:#23214a;--danger:#ff7b86;--shadow:0 10px 40px rgba(0,0,0,.6);
  }
}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 var(--sans);display:flex;flex-direction:column}
[hidden]{display:none!important}
h1,h2,h3{margin:0}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 16px;background:var(--panel);border-bottom:1px solid var(--line);flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;min-width:0}
.logo{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:8px;background:var(--accent);color:var(--accent-fg);font-weight:700}
.brand h1{font-size:16px;letter-spacing:.2px}
.project{color:var(--mute);font-family:var(--mono);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:40vw}
.actions,.bar-actions,.diff-tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.btn{font:inherit;padding:6px 12px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);color:var(--text);cursor:pointer}
.btn:hover:not(:disabled){border-color:var(--accent)}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.primary{background:var(--accent);color:var(--accent-fg);border-color:var(--accent);font-weight:600}
.btn.danger{color:var(--danger);border-color:var(--danger);background:transparent}
.btn.danger:hover:not(:disabled){background:var(--delbg)}
.btn.ghost{background:transparent}
.btn:focus-visible,.inp:focus-visible,.sel:focus-visible,.cp:focus-visible,.file:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.inp,.sel{font:inherit;padding:6px 10px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--text);min-width:0}
.inp{flex:1 1 160px}
.inp.small{flex:0 1 200px}
.layout{flex:1;min-height:0;display:grid;grid-template-columns:320px 1fr;gap:0}
.timeline{background:var(--panel);border-right:1px solid var(--line);overflow:auto;padding:12px}
.timeline h2,.detail h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--mute);margin:2px 4px 10px}
.cp-list{display:flex;flex-direction:column;gap:6px}
.cp{display:block;width:100%;text-align:left;font:inherit;color:inherit;background:var(--panel2);border:1px solid transparent;border-radius:10px;padding:8px 10px;cursor:pointer}
.cp:hover{border-color:var(--line)}
.cp.sel{border-color:var(--accent);background:var(--panel);box-shadow:0 0 0 1px var(--accent) inset}
.cp-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.cp .ref{font-family:var(--mono);font-weight:700}
.cp .when{color:var(--mute);font-size:12px;margin-left:auto}
.cp .label{margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text)}
.cp .label.none{color:var(--mute);font-style:italic}
.cp .nums{margin-top:2px;font-family:var(--mono);font-size:12px}
.n-a{color:var(--add)}.n-m{color:var(--mod)}.n-d{color:var(--del)}
.badge{font-size:11px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);background:var(--panel);color:var(--mute);font-weight:600}
.badge.claude{color:#c2703a;border-color:#c2703a}
.badge.cursor{color:#2f9fb8;border-color:#2f9fb8}
.badge.manual{color:var(--accent);border-color:var(--accent)}
.badge.undo{color:var(--hunk);border-color:var(--hunk)}
.badge.watch{color:var(--add);border-color:var(--add)}
.detail{display:grid;grid-template-rows:auto minmax(120px,34%) 1fr;min-width:0;min-height:0}
.bar{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.range{font-weight:600}
.range .dim{color:var(--mute);font-weight:400;font-family:var(--mono);font-size:12px}
.files-pane{display:flex;flex-direction:column;min-height:0;border-bottom:1px solid var(--line)}
.filters{display:flex;gap:8px;align-items:center;padding:8px 16px;flex-wrap:wrap}
.count{color:var(--mute);font-size:12px;margin-left:auto}
.file-list{overflow:auto;padding:0 8px 8px}
.file{display:flex;align-items:center;gap:10px;width:100%;text-align:left;font:inherit;color:inherit;background:transparent;border:0;border-radius:8px;padding:5px 8px;cursor:pointer}
.file:hover{background:var(--panel2)}
.file.sel{background:var(--panel2);box-shadow:0 0 0 1px var(--accent) inset}
.kind{flex:none;width:22px;height:22px;display:grid;place-items:center;border-radius:6px;font-family:var(--mono);font-weight:700;font-size:12px}
.kind.A{background:var(--addbg);color:var(--add)}
.kind.M{background:var(--modbg);color:var(--mod)}
.kind.D{background:var(--delbg);color:var(--del)}
.kind.T{background:var(--hunkbg);color:var(--hunk)}
.file .p{font-family:var(--mono);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
.file .p .dir{color:var(--mute)}
.file .s{color:var(--mute);font-size:12px;white-space:nowrap;margin-left:auto}
.empty{color:var(--mute);padding:18px 12px;text-align:center}
.diff-pane{display:flex;flex-direction:column;min-height:0}
.diff-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 16px;flex-wrap:wrap}
.diff-title{display:flex;gap:10px;align-items:baseline;min-width:0;flex-wrap:wrap}
.path{font-family:var(--mono);font-weight:600;word-break:break-all}
.summary{color:var(--mute);font-size:12px}
.diff{flex:1;overflow:auto;margin:0 16px 16px;border:1px solid var(--line);border-radius:10px;background:var(--panel);font-family:var(--mono);font-size:12.5px}
.ln{white-space:pre;padding:0 12px;min-height:1.45em}
.ln.add{background:var(--addbg);color:var(--add)}
.ln.del{background:var(--delbg);color:var(--del)}
.ln.chg{background:var(--modbg);color:var(--mod)}
.ln.hunk,.ln.meta{background:var(--hunkbg);color:var(--hunk)}
.ln.note{color:var(--mute);white-space:pre-wrap}
.modal{position:fixed;inset:0;background:rgba(10,14,20,.55);display:grid;place-items:center;padding:16px;z-index:10}
.dialog{width:min(560px,100%);max-height:88vh;display:flex;flex-direction:column;gap:10px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px;box-shadow:var(--shadow)}
.dialog h3{font-size:16px}
.intro{margin:0;color:var(--mute)}
.modal-body{overflow:auto;border:1px solid var(--line);border-radius:10px;min-height:48px;max-height:42vh;background:var(--panel2)}
.modal-body .row{display:flex;gap:10px;padding:4px 10px;font-family:var(--mono);font-size:12.5px;align-items:center}
.modal-body .act{flex:none;width:76px;color:var(--mod);font-size:11px;text-transform:uppercase;letter-spacing:.04em}
.modal-body .act.delete{color:var(--del)}
.modal-body .act.recreate{color:var(--add)}
.modal-body .p{word-break:break-all}
.modal-body .msg{padding:12px;color:var(--mute)}
.modal-body .msg.err{color:var(--del)}
.dialog-actions{display:flex;justify-content:flex-end;gap:8px}
.toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);background:var(--text);color:var(--bg);padding:9px 16px;border-radius:10px;max-width:90vw;z-index:20;box-shadow:var(--shadow)}
.toast.err{background:var(--danger);color:#fff}
@media (max-width:820px){
  body{display:block;height:auto}
  .layout{display:block}
  .timeline{border-right:0;border-bottom:1px solid var(--line);max-height:38vh}
  .detail{display:block}
  .files-pane{max-height:40vh}
  .diff{min-height:240px;max-height:70vh}
  .project{max-width:30vw}
}
@media (prefers-reduced-motion:no-preference){.btn,.cp,.file{transition:background .12s,border-color .12s}}
'''

APP_JS = r'''"use strict";
// OZ-012: undo-ai local UI. All user data is inserted with textContent only (no HTML parsing of data).
(function () {
  var state = {
    cps: [], status: null, sel: null, mode: "changed", changes: [], kind: "", filter: "",
    path: null, rangeNote: "", seq: 0, modalSeq: 0
  };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined && text !== null) { e.textContent = String(text); }
    return e;
  }
  function clear(n) { while (n.firstChild) { n.removeChild(n.firstChild); } }

  function api(method, url, body) {
    var opt = { method: method, credentials: "same-origin", headers: {} };
    if (method === "POST") {
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body || {});
    }
    return fetch(url, opt).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; },
        function () { return { ok: false, status: r.status, data: { error: "unexpected response" } }; });
    }).then(function (res) {
      if (!res.ok) { throw new Error((res.data && res.data.error) || ("HTTP " + res.status)); }
      return res.data;
    });
  }

  var toastTimer = null;
  function toast(msg, isErr) {
    var t = $("toast");
    t.textContent = msg;
    t.className = isErr ? "toast err" : "toast";
    t.hidden = false;
    if (toastTimer) { clearTimeout(toastTimer); }
    toastTimer = setTimeout(function () { t.hidden = true; }, isErr ? 7000 : 3500);
  }
  function fail(err) { toast(err && err.message ? err.message : "Something went wrong", true); }

  function ago(ns) {
    var s = Math.max(0, Date.now() / 1000 - ns / 1e9);
    if (s < 60) { return Math.floor(s) + "s ago"; }
    if (s < 3600) { return Math.floor(s / 60) + "m ago"; }
    if (s < 86400) { return Math.floor(s / 3600) + "h ago"; }
    return Math.floor(s / 86400) + "d ago";
  }
  function fullTime(ns) { return new Date(ns / 1e6).toLocaleString(); }

  // ---------------------------------------------------------------- timeline
  function cpRow(cp, idx) {
    var b = el("button", "cp");
    b.type = "button";
    if (state.sel && state.sel.id === cp.id) { b.className += " sel"; }
    var r1 = el("div", "cp-row");
    r1.appendChild(el("span", "ref", cp.ref));
    r1.appendChild(el("span", "badge " + safeClass(cp.source), cp.source));
    var w = el("span", "when", ago(cp.time_ns));
    w.title = fullTime(cp.time_ns);
    r1.appendChild(w);
    b.appendChild(r1);
    b.appendChild(el("div", cp.label ? "label" : "label none", cp.label || "(no label)"));
    var nums = el("div", "nums");
    nums.appendChild(el("span", "n-a", "+" + cp.added));
    nums.appendChild(document.createTextNode(" "));
    nums.appendChild(el("span", "n-m", "~" + cp.modified));
    nums.appendChild(document.createTextNode(" "));
    nums.appendChild(el("span", "n-d", "-" + cp.deleted));
    b.appendChild(nums);
    b.addEventListener("click", function () { select(cp); });
    b.setAttribute("data-idx", String(idx));
    return b;
  }

  function safeClass(s) { return /^[a-z0-9_-]+$/i.test(s) ? s : "other"; }

  function renderTimeline() {
    var box = $("cp-list");
    clear(box);
    var n = state.status && state.status.changes ? state.status.changes.length : 0;
    var w = el("button", state.sel ? "cp" : "cp sel");
    w.type = "button";
    var r1 = el("div", "cp-row");
    r1.appendChild(el("span", "ref", "Working tree"));
    r1.appendChild(el("span", "when", n + (n === 1 ? " change" : " changes")));
    w.appendChild(r1);
    w.appendChild(el("div", "label none", "since the latest checkpoint"));
    w.addEventListener("click", function () { select(null); });
    box.appendChild(w);
    if (!state.cps.length) {
      box.appendChild(el("div", "empty", "No checkpoints yet. Use Snapshot to create the first one."));
    }
    state.cps.forEach(function (cp, i) { box.appendChild(cpRow(cp, i)); });
  }

  // ------------------------------------------------------------------ header
  function renderHeader() {
    $("project").textContent = state.status ? state.status.project : "";
    var redo = state.status && state.status.redo;
    var b = $("btn-redo");
    b.disabled = !(redo && redo.available && !redo.stale);
    b.title = !redo || !redo.available ? "Nothing to redo" : (redo.stale ? "Newer checkpoints exist; redo is no longer possible" : "Revert the last undo");
  }

  // -------------------------------------------------------------- selection
  function range() {
    var cps = state.cps;
    if (!state.sel) {
      if (!cps.length) { return null; }
      return { from: cps[0].id, to: "working", text: cps[0].ref + " \u2192 working tree" };
    }
    var i = cps.findIndex(function (c) { return c.id === state.sel.id; });
    if (state.mode === "since") {
      return { from: state.sel.id, to: "working", text: state.sel.ref + " \u2192 working tree" };
    }
    var prev = i >= 0 && i + 1 < cps.length ? cps[i + 1] : null;
    return { from: prev ? prev.id : "root", to: state.sel.id, text: (prev ? prev.ref : "(empty)") + " \u2192 " + state.sel.ref };
  }

  function select(cp) {
    state.sel = cp;
    state.path = null;
    $("mode").hidden = !cp;
    $("btn-restore-cp").hidden = !cp;
    renderTimeline();
    loadChanges();
  }

  function loadChanges() {
    var r = range();
    var mine = ++state.seq;
    clearDiff();
    if (!r) {
      state.changes = [];
      $("range").textContent = "No checkpoints yet";
      renderFiles();
      return;
    }
    var rg = $("range");
    clear(rg);
    rg.appendChild(el("span", null, r.text));
    api("GET", "/api/changes?from=" + encodeURIComponent(r.from) + "&to=" + encodeURIComponent(r.to)).then(function (d) {
      if (mine !== state.seq) { return; }
      state.changes = d.changes;
      renderFiles();
    }).catch(fail);
  }

  // ------------------------------------------------------------------- files
  function splitPath(p) {
    var i = p.lastIndexOf("/");
    return i < 0 ? ["", p] : [p.slice(0, i + 1), p.slice(i + 1)];
  }

  function renderFiles() {
    var box = $("file-list");
    clear(box);
    var q = state.filter.toLowerCase();
    var rows = state.changes.filter(function (c) {
      return (!state.kind || c.kind === state.kind) && (!q || c.path.toLowerCase().indexOf(q) >= 0);
    });
    $("file-count").textContent = rows.length + " of " + state.changes.length + " files";
    if (!rows.length) {
      box.appendChild(el("div", "empty", state.changes.length ? "No file matches the filter." : "No differences."));
      return;
    }
    rows.forEach(function (c) {
      var b = el("button", state.path === c.path ? "file sel" : "file");
      b.type = "button";
      b.appendChild(el("span", "kind " + safeClass(c.kind), c.kind === "A" ? "+" : c.kind === "D" ? "-" : c.kind === "T" ? "x" : "~"));
      var parts = splitPath(c.path);
      var p = el("span", "p");
      p.title = c.path;
      p.appendChild(el("span", "dir", parts[0]));
      p.appendChild(document.createTextNode(parts[1]));
      b.appendChild(p);
      b.appendChild(el("span", "s", c.summary));
      b.addEventListener("click", function () { openFile(c.path); });
      box.appendChild(b);
    });
  }

  // -------------------------------------------------------------------- diff
  function clearDiff() {
    $("diff-path").textContent = "";
    $("diff-summary").textContent = "";
    $("diff-filter").hidden = true;
    $("diff-filter").value = "";
    $("btn-restore-file").hidden = true;
    var d = $("diff");
    clear(d);
    d.appendChild(el("div", "empty", "Select a file to see what changed."));
  }

  function lineClass(s) {
    if (s.indexOf("+++") === 0 || s.indexOf("---") === 0) { return "ln meta"; }
    if (s.indexOf("@@") === 0) { return "ln hunk"; }
    if (s.charAt(0) === "+") { return "ln add"; }
    if (s.charAt(0) === "-") { return "ln del"; }
    if (s.charAt(0) === "~") { return "ln chg"; }
    return "ln";
  }

  function openFile(path) {
    var r = range();
    if (!r) { return; }
    state.path = path;
    renderFiles();
    var mine = ++state.seq;
    api("GET", "/api/diff?from=" + encodeURIComponent(r.from) + "&to=" + encodeURIComponent(r.to) +
      "&path=" + encodeURIComponent(path)).then(function (d) {
      if (mine !== state.seq) { return; }
      var x = d.explanation;
      $("diff-path").textContent = d.path;
      $("diff-summary").textContent = x.kind + " \u00b7 " + x.summary;
      $("btn-restore-file").hidden = false;
      $("diff-filter").hidden = false;
      $("diff-filter").value = "";
      var box = $("diff");
      clear(box);
      if (!x.lines.length) { box.appendChild(el("div", "ln note", x.note || "No textual preview for this file.")); }
      x.lines.forEach(function (s) { box.appendChild(el("div", lineClass(s), s)); });
      if (x.truncated) { box.appendChild(el("div", "ln note", "... preview truncated")); }
      box.scrollTop = 0;
    }).catch(fail);
  }

  function filterDiff() {
    var q = $("diff-filter").value.toLowerCase();
    var kids = $("diff").children;
    for (var i = 0; i < kids.length; i++) {
      kids[i].hidden = !!q && kids[i].textContent.toLowerCase().indexOf(q) < 0;
    }
  }

  // ------------------------------------------------------------------- modal
  var modal = { cfg: null };

  function closeModal() {
    $("modal").hidden = true;
    modal.cfg = null;
    state.modalSeq++;
  }

  function renderPlan(plan) {
    var body = $("modal-body");
    clear(body);
    if (plan.message && !plan.changes.length) { body.appendChild(el("div", "msg", plan.message)); }
    plan.changes.forEach(function (c) {
      var row = el("div", "row");
      row.appendChild(el("span", "act " + safeClass(c.action.split(" ")[0]), c.action));
      row.appendChild(el("span", "p", c.path));
      body.appendChild(row);
    });
    (plan.kept || []).forEach(function (p) {
      var row = el("div", "row");
      row.appendChild(el("span", "act", "keep"));
      row.appendChild(el("span", "p", p));
      body.appendChild(row);
    });
  }

  // cfg: {title, intro, url, body, preview (bool), input (bool), apply}
  function openModal(cfg) {
    modal.cfg = cfg;
    var mine = ++state.modalSeq;
    $("modal-title").textContent = cfg.title;
    $("modal-intro").textContent = cfg.intro;
    $("modal-apply").textContent = cfg.apply;
    $("modal-apply").disabled = true;
    $("modal-input").hidden = !cfg.input;
    $("modal-input").value = "";
    var body = $("modal-body");
    clear(body);
    body.hidden = !cfg.preview;
    $("modal").hidden = false;
    if (!cfg.preview) {
      $("modal-apply").disabled = false;
      if (cfg.input) { $("modal-input").focus(); }
      return;
    }
    body.appendChild(el("div", "msg", "Loading preview..."));
    var req = {};
    Object.keys(cfg.body).forEach(function (k) { req[k] = cfg.body[k]; });
    req.dry_run = true;
    api("POST", cfg.url, req).then(function (plan) {
      if (mine !== state.modalSeq) { return; }
      renderPlan(plan);
      $("modal-apply").disabled = !plan.changes.length;
      $("modal-apply").focus();
    }).catch(function (e) {
      if (mine !== state.modalSeq) { return; }
      clear(body);
      body.appendChild(el("div", "msg err", e.message));
    });
  }

  function applyModal() {
    var cfg = modal.cfg;
    if (!cfg) { return; }
    var req = {};
    Object.keys(cfg.body).forEach(function (k) { req[k] = cfg.body[k]; });
    if (cfg.input) { req.label = $("modal-input").value; }
    if (cfg.preview) { req.dry_run = false; }
    $("modal-apply").disabled = true;
    api("POST", cfg.url, req).then(function (d) {
      closeModal();
      var msg = d.message || "";
      if (typeof d.restored === "number") {
        msg = "Restored " + d.restored + (d.restored === 1 ? " file" : " files") + ". Redo is available.";
      } else if (cfg.url === "/api/snap") {
        msg = d.created ? "Checkpoint " + d.checkpoint.id + " saved." : "Nothing changed since the last checkpoint.";
      }
      var errs = d.errors || [];
      if (errs.length) { msg += " " + errs.length + " not restored: " + errs[0].path + ": " + errs[0].error; }
      toast(msg || "Done", errs.length > 0);
      return reload();
    }).catch(function (e) { $("modal-apply").disabled = false; fail(e); });
  }

  // ----------------------------------------------------------------- actions
  function restoreCheckpoint() {
    if (!state.sel) { return; }
    openModal({ title: "Restore to checkpoint " + state.sel.ref, preview: true, url: "/api/undo",
      intro: "The working tree will match checkpoint " + state.sel.id + ". A safety checkpoint is saved first, so you can Redo.",
      body: { ref: state.sel.id, paths: [] }, apply: "Restore" });
  }

  function restoreFile() {
    if (!state.path) { return; }
    var target = state.sel || state.cps[0];
    if (!target) { return; }
    openModal({ title: "Undo " + state.path, preview: true, url: "/api/undo",
      intro: "Only this file returns to its state at checkpoint " + target.ref + ". A safety checkpoint is saved first.",
      body: { ref: target.id, paths: [state.path] }, apply: "Undo file" });
  }

  function redo() {
    openModal({ title: "Redo", preview: true, url: "/api/redo",
      intro: "Reverts your last undo. A safety checkpoint is saved first.", body: {}, apply: "Redo" });
  }

  function snapshot() {
    openModal({ title: "Create checkpoint", preview: false, url: "/api/snap", input: true,
      intro: "Save the current state of the project. Optional label:", body: {}, apply: "Create" });
  }

  // -------------------------------------------------------------------- load
  function reload() {
    return Promise.all([api("GET", "/api/log"), api("GET", "/api/status")]).then(function (r) {
      state.cps = r[0].checkpoints;
      state.status = r[1];
      if (state.sel) {
        var id = state.sel.id;
        state.sel = state.cps.find(function (c) { return c.id === id; }) || null;
        if (!state.sel) { $("mode").hidden = true; $("btn-restore-cp").hidden = true; }
      }
      renderHeader();
      renderTimeline();
      loadChanges();
    }).catch(fail);
  }

  function init() {
    $("btn-snap").addEventListener("click", snapshot);
    $("btn-redo").addEventListener("click", redo);
    $("btn-refresh").addEventListener("click", reload);
    $("btn-restore-cp").addEventListener("click", restoreCheckpoint);
    $("btn-restore-file").addEventListener("click", restoreFile);
    $("modal-cancel").addEventListener("click", closeModal);
    $("modal-apply").addEventListener("click", applyModal);
    $("modal-input").addEventListener("keydown", function (e) { if (e.key === "Enter") { applyModal(); } });
    $("modal").addEventListener("click", function (e) { if (e.target === $("modal")) { closeModal(); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("modal").hidden) { closeModal(); } });
    $("mode").addEventListener("change", function () { state.mode = $("mode").value; state.path = null; loadChanges(); });
    $("file-filter").addEventListener("input", function () { state.filter = $("file-filter").value; renderFiles(); });
    $("kind-filter").addEventListener("change", function () { state.kind = $("kind-filter").value; renderFiles(); });
    $("diff-filter").addEventListener("input", filterDiff);
    document.addEventListener("visibilitychange", function () { if (!document.hidden && $("modal").hidden) { reload(); } });
    clearDiff();
    reload();
  }

  init();
})();
'''
