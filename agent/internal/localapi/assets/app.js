"use strict";
// Filearr local web UI. Everything that touches the CATALOG is read-only: the
// search, filter, report, status and log surfaces issue GET only, and there is
// no code path here that writes an item or its metadata.
//
// The Controls tab is the one exception to "GET only", and it is not an
// exception to read-only: it POSTs to /api/control/* to administer THIS AGENT —
// pause/resume its scanning, trigger a scan, edit its schedule, manage its scan
// roots — each permitted or refused by the central policy. Those POSTs always
// require the session cookie (set by opening a sign-in link), even on an
// agent whose policy lets reads through anonymously.

(function () {
  // ---- theme (2026-08-25) --------------------------------------------------
  // Three states: "" (follow the OS), "light", "dark". Stored per browser;
  // applied as data-theme on <html> so app.css's variable blocks pick it up.
  var THEME_KEY = "filearr-agent-theme";
  function readTheme() {
    try { return localStorage.getItem(THEME_KEY) || ""; } catch (e) { return ""; }
  }
  function applyTheme(mode) {
    var root = document.documentElement;
    if (mode === "light" || mode === "dark") root.setAttribute("data-theme", mode);
    else root.removeAttribute("data-theme");
    var btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.textContent = mode === "light" ? "☀" : mode === "dark" ? "☾" : "◐";
      btn.title = "Theme: " + (mode || "follows the system") + ". Click to cycle system → light → dark.";
    }
  }
  applyTheme(readTheme());
  var themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var next = { "": "light", "light": "dark", "dark": "" }[readTheme()] || "";
      try { if (next) localStorage.setItem(THEME_KEY, next); else localStorage.removeItem(THEME_KEY); } catch (e) { /* private mode */ }
      applyTheme(next);
    });
  }

  // Topbar sync chip: central reachability at a glance on every tab, refreshed
  // each minute (the Status tab re-renders it with the full detail).
  function refreshSyncChip() {
    fetch("/api/settings", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (st) { if (st) renderSyncChip(syncSummary(st.sync), st.sync); })
      .catch(function () { /* the Status tab reports the error */ });
  }
  refreshSyncChip();
  setInterval(refreshSyncChip, 60000);

  var qInput = document.getElementById("q");
  var form = document.getElementById("search-form");
  var results = document.getElementById("results");
  var body = document.getElementById("results-body");
  var meta = document.getElementById("meta");
  var errBox = document.getElementById("error");
  var empty = document.getElementById("empty");
  var bannerScope = document.getElementById("banner-scope");
  var bannerStale = document.getElementById("banner-stale");
  var scopePreds = document.getElementById("scope-preds");
  var indexStatus = document.getElementById("index-status");

  var LIMIT = 200;
  var debounceTimer = null;
  var inflight = null; // AbortController for the current request
  var lastRows = [];   // last rendered result rows (export + client sort)
  var selectedKind = ""; // active category chip

  // ---- shared helpers -------------------------------------------------------

  function fmtSize(n) {
    if (n === null || n === undefined || n === "") return "";
    n = Number(n);
    if (isNaN(n)) return "";
    if (n < 1024) return n + " B";
    var units = ["KiB", "MiB", "GiB", "TiB", "PiB"];
    var v = n, i = -1;
    do { v /= 1024; i++; } while (v >= 1024 && i < units.length - 1);
    return (v >= 10 ? v.toFixed(0) : v.toFixed(1)) + " " + units[i];
  }

  function fmtMtime(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "2-digit",
      hour: "2-digit", minute: "2-digit"
    });
  }

  function splitPath(rel) {
    var i = rel.lastIndexOf("/");
    if (i < 0) return { dir: "", name: rel };
    return { dir: rel.slice(0, i + 1), name: rel.slice(i + 1) };
  }

  function fullPath(row) {
    var rel = row.rel_path || "";
    if (row.root) {
      var sep = row.root.indexOf("\\") >= 0 ? "\\" : "/";
      return row.root.replace(/[\/\\]+$/, "") + sep + rel;
    }
    return rel;
  }

  function clearError() { errBox.hidden = true; errBox.textContent = ""; }
  function showError(msg) {
    errBox.hidden = false;
    errBox.textContent = msg;
    results.hidden = true;
    empty.hidden = true;
  }

  function renderScope(scope, stale) {
    var active = scope && scope.active;
    bannerScope.hidden = !active;
    if (active) {
      var preds = (scope.predicates || []);
      scopePreds.textContent = preds.length ? preds.join("  ·  ") : "";
    }
    bannerStale.hidden = !stale;
  }

  function copyToClipboard(text, btn) {
    function ok() {
      var prev = btn.textContent;
      btn.textContent = "Copied";
      btn.classList.add("copied");
      setTimeout(function () { btn.textContent = prev; btn.classList.remove("copied"); }, 1200);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(ok, function () { fallbackCopy(text, ok); });
    } else {
      fallbackCopy(text, ok);
    }
  }
  function fallbackCopy(text, ok) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "absolute";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); ok(); } catch (e) { /* no-op */ }
    document.body.removeChild(ta);
  }

  function downloadText(name, text, mime) {
    var blob = new Blob([text], { type: mime || "text/plain" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
  }

  function csvEscape(v) {
    var s = v === null || v === undefined ? "" : String(v);
    if (/[",\n\r]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }
  function toCSV(header, rows) {
    var out = [header.map(csvEscape).join(",")];
    rows.forEach(function (r) { out.push(r.map(csvEscape).join(",")); });
    return out.join("\r\n") + "\r\n";
  }

  function stamp() {
    var d = new Date();
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return "" + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate());
  }

  function kindBadge(kind) {
    var b = document.createElement("span");
    b.className = "badge";
    b.textContent = kind || "—";
    return b;
  }

  // ---- search tab -----------------------------------------------------------

  function effectiveQuery() {
    var q = qInput.value.trim();
    if (selectedKind) q = (q ? q + " " : "") + "kind:" + selectedKind;
    return q;
  }

  function sortRows(rows) {
    var mode = document.getElementById("sort").value;
    if (!mode) return rows;
    var copy = rows.slice();
    if (mode === "name") {
      copy.sort(function (a, b) { return (a.filename || "").localeCompare(b.filename || ""); });
    } else if (mode === "size") {
      copy.sort(function (a, b) { return (b.size || 0) - (a.size || 0); });
    } else if (mode === "newest") {
      copy.sort(function (a, b) { return (b.mtime || "").localeCompare(a.mtime || ""); });
    }
    return copy;
  }

  function render(data) {
    clearError();
    renderScope(data.scope, data.scope && data.scope.stale);
    body.textContent = "";
    lastRows = data.rows || [];
    setExportEnabled(lastRows.length > 0);

    var rows = sortRows(lastRows);
    if (rows.length === 0) {
      results.hidden = true;
      empty.hidden = false;
      meta.textContent = describeMeta(data, 0);
      return;
    }
    empty.hidden = true;
    results.hidden = false;

    var frag = document.createDocumentFragment();
    rows.forEach(function (row) {
      var tr = document.createElement("tr");

      var tdKind = document.createElement("td");
      tdKind.className = "col-kind";
      tdKind.appendChild(kindBadge(row.kind));
      tr.appendChild(tdKind);

      var tdPath = document.createElement("td");
      tdPath.className = "path";
      var parts = splitPath(row.rel_path || "");
      if (parts.dir) {
        var dir = document.createElement("span");
        dir.className = "dir";
        dir.textContent = parts.dir;
        tdPath.appendChild(dir);
      }
      var name = document.createElement("span");
      name.className = "name";
      name.textContent = parts.name;
      tdPath.appendChild(name);
      if (row.fuzzy_matched) {
        var tag = document.createElement("span");
        tag.className = "fuzzy-tag";
        tag.textContent = "fuzzy";
        tdPath.appendChild(tag);
      }
      tr.appendChild(tdPath);

      var tdSize = document.createElement("td");
      tdSize.className = "col-size";
      tdSize.textContent = fmtSize(row.size);
      tr.appendChild(tdSize);

      var tdMod = document.createElement("td");
      tdMod.className = "col-mod";
      tdMod.textContent = fmtMtime(row.mtime);
      tr.appendChild(tdMod);

      var tdCopy = document.createElement("td");
      tdCopy.className = "col-copy";
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "copy-btn";
      btn.textContent = "Copy path";
      btn.addEventListener("click", function () { copyToClipboard(fullPath(row), btn); });
      tdCopy.appendChild(btn);
      tr.appendChild(tdCopy);

      frag.appendChild(tr);
    });
    body.appendChild(frag);
    meta.textContent = describeMeta(data, rows.length);
  }

  function describeMeta(data, shown) {
    var bits = [];
    bits.push(shown + (data.truncated ? "+" : "") + " result" + (shown === 1 ? "" : "s"));
    if (typeof data.elapsed_ms === "number") bits.push(data.elapsed_ms + " ms");
    if (data.fuzzy) bits.push("includes fuzzy matches");
    if (data.truncated) bits.push("result window truncated");
    return bits.join(" · ");
  }

  function search(q) {
    if (inflight) { inflight.abort(); }
    if (!q) {
      results.hidden = true;
      empty.hidden = true;
      meta.textContent = "";
      lastRows = [];
      setExportEnabled(false);
      clearError();
      return;
    }
    var ctrl = new AbortController();
    inflight = ctrl;
    meta.textContent = "Searching…";
    var url = "api/query?q=" + encodeURIComponent(q) + "&limit=" + LIMIT;
    fetch(url, { method: "GET", credentials: "same-origin", signal: ctrl.signal, headers: { "Accept": "application/json" } })
      .then(function (resp) {
        return resp.json().then(function (data) { return { status: resp.status, data: data }; });
      })
      .then(function (r) {
        if (ctrl !== inflight) return; // superseded
        if (r.status === 200) {
          render(r.data);
        } else {
          var msg = r.data && (r.data.reason || r.data.error) ? (r.data.error + (r.data.reason ? ": " + r.data.reason : "")) : ("query failed (HTTP " + r.status + ")");
          showError(msg);
          if (r.data && r.data.scope) renderScope(r.data.scope, r.data.scope.stale);
        }
      })
      .catch(function (e) {
        if (e && e.name === "AbortError") return;
        showError("network error: " + (e && e.message ? e.message : e));
      });
  }

  function runSearch() { search(effectiveQuery()); }

  function setExportEnabled(on) {
    document.getElementById("export-csv").disabled = !on;
    document.getElementById("export-json").disabled = !on;
  }

  document.getElementById("export-csv").addEventListener("click", function () {
    var rows = sortRows(lastRows).map(function (r) {
      return [fullPath(r), r.filename, r.extension || "", r.kind || "", r.group || "", r.size, r.mtime, r.quick_hash || "", r.content_hash || ""];
    });
    downloadText("filearr-agent-search-" + stamp() + ".csv",
      toCSV(["path", "filename", "extension", "kind", "group", "size", "mtime", "quick_hash", "content_hash"], rows),
      "text/csv");
  });
  document.getElementById("export-json").addEventListener("click", function () {
    downloadText("filearr-agent-search-" + stamp() + ".json",
      JSON.stringify(sortRows(lastRows), null, 2), "application/json");
  });
  document.getElementById("sort").addEventListener("change", function () {
    if (lastRows.length) render({ rows: lastRows, scope: null });
  });

  // Category chips: fed by the local categories report; each chip toggles a
  // kind:<category> term composed into the query (console-parity pills).
  function loadChips() {
    fetch("api/reports/categories?limit=12", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (page) {
        if (!page || !page.rows || !page.rows.length) return;
        var wrap = document.getElementById("chips");
        wrap.textContent = "";
        page.rows.forEach(function (row) {
          var cat = row[0], count = row[1];
          if (!cat || cat === "(unclassified)") return;
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "chip";
          chip.textContent = cat + " ";
          var n = document.createElement("span");
          n.className = "chip-count";
          n.textContent = Number(count).toLocaleString();
          chip.appendChild(n);
          chip.addEventListener("click", function () {
            selectedKind = selectedKind === cat ? "" : cat;
            Array.prototype.forEach.call(wrap.children, function (c) {
              c.classList.toggle("active", c === chip && selectedKind !== "");
            });
            runSearch();
          });
          wrap.appendChild(chip);
        });
      })
      .catch(function () { /* chips are progressive enhancement */ });
  }

  function loadStatus() {
    fetch("api/status", { method: "GET", credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (s) {
        if (!s) return;
        if (typeof s.item_count === "number") {
          indexStatus.textContent = s.item_count.toLocaleString() + " items indexed" +
            (s.index_ready ? "" : " (index not ready)");
        }
        renderScope(s.scope, s.policy_stale);
      })
      .catch(function () { /* status is best-effort */ });
  }

  qInput.addEventListener("input", function () {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(runSearch, 180);
  });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    clearTimeout(debounceTimer);
    runSearch();
  });

  loadStatus();
  loadChips();

  // ---- tabs -----------------------------------------------------------------

  var panels = {
    search: document.getElementById("panel-search"),
    filters: document.getElementById("panel-filters"),
    reports: document.getElementById("panel-reports"),
    controls: document.getElementById("panel-controls"),
    status: document.getElementById("panel-status"),
    logs: document.getElementById("panel-logs")
  };
  var tabs = {
    search: document.getElementById("tab-search"),
    filters: document.getElementById("tab-filters"),
    reports: document.getElementById("tab-reports"),
    controls: document.getElementById("tab-controls"),
    status: document.getElementById("tab-status"),
    logs: document.getElementById("tab-logs")
  };
  var logsTimer = null;

  function showTab(name) {
    Object.keys(panels).forEach(function (k) {
      panels[k].hidden = k !== name;
      tabs[k].classList.toggle("active", k === name);
      tabs[k].setAttribute("aria-selected", k === name ? "true" : "false");
    });
    if (logsTimer) { clearInterval(logsTimer); logsTimer = null; }
    if (name === "status") loadStatusPanel();
    if (name === "reports") initReports();
    if (name === "filters") initBuilder();
    if (name === "controls") initControls();
    if (name === "logs") {
      loadLogs();
      logsTimer = setInterval(loadLogs, 5000);
    }
  }
  Object.keys(tabs).forEach(function (k) {
    tabs[k].addEventListener("click", function () { showTab(k); });
  });

  // A link from the tray icon names the tab to open (/#controls). The hash is
  // cleared so that a reload does not jump back to that tab.
  function openTabFromHash() {
    var name = location.hash.slice(1);
    if (!Object.prototype.hasOwnProperty.call(tabs, name)) return;
    history.replaceState(null, "", location.pathname + location.search);
    showTab(name);
  }

  // ---- status tab -----------------------------------------------------------

  function kvRow(dl, key, value) {
    var dt = document.createElement("dt");
    dt.textContent = key;
    var dd = document.createElement("dd");
    dd.textContent = value === null || value === undefined || value === "" ? "—" : String(value);
    dl.appendChild(dt); dl.appendChild(dd);
  }
  function kvSection(dl, title) {
    var div = document.createElement("div");
    div.className = "kv-section";
    div.textContent = title;
    dl.appendChild(div);
  }

  function renderRoots(roots) {
    var wrap = document.getElementById("roots-wrap");
    var tbody = document.getElementById("roots-body");
    tbody.textContent = "";
    if (!roots || !roots.length) { wrap.hidden = true; return; }
    wrap.hidden = false;
    roots.forEach(function (r) {
      var tr = document.createElement("tr");
      var ls = r.last_scan || {};
      function td(v, cls) {
        var t = document.createElement("td");
        if (cls) t.className = cls;
        t.textContent = v === null || v === undefined || v === "" ? "—" : String(v);
        tr.appendChild(t);
        return t;
      }
      td(r.path, "path-cell");
      // The resolved network location, with the layer that supplied it. A root
      // with none is called out explicitly: it is cataloged normally but carries
      // no network-open link, and nothing else on this page would say so.
      td(r.share_location
        ? r.share_location + (r.share_source ? "  (" + r.share_source + ")" : "")
        : (r.share_ambiguous ? "ambiguous — two shares cover this root" : "no share mapping"),
        "path-cell");
      td(Number(r.items || 0).toLocaleString(), "num");
      td(fmtSize(r.bytes), "num");
      td(ls.finished_at ? fmtMtime(ls.finished_at) : (ls.status === "running" ? "running…" : "never"));
      var st = td(ls.status || "—");
      if (ls.status) st.firstChild && (st.textContent = "");
      if (ls.status) {
        var b = document.createElement("span");
        b.className = "badge badge-" + ls.status;
        b.textContent = ls.status;
        st.textContent = "";
        st.appendChild(b);
      }
      td(ls.seen !== undefined ? Number(ls.seen).toLocaleString() : "—", "num");
      td(ls.new !== undefined ? Number(ls.new).toLocaleString() : "—", "num");
      td(ls.changed !== undefined ? Number(ls.changed).toLocaleString() : "—", "num");
      td(ls.duration_seconds !== undefined && ls.duration_seconds !== null && ls.status !== "running"
        ? ls.duration_seconds + " s" : "—", "num");
      tbody.appendChild(tr);
    });
  }

  // ---- Status: sync with central (2026-08-25) --------------------------------
  // One row per central-facing loop with the last success, the failure streak
  // and the backoff in effect — the answer to "is central overloaded, down, or
  // is it just me?" without reading the log.
  var SYNC_CHANNELS = [
    ["policy", "Policy poll"],
    ["commands", "Command poll"],
    ["replication", "Replication push"]
  ];
  var SYNC_CLASS_TEXT = {
    maintenance: "central is in maintenance mode — pushes are held, nothing is lost",
    overloaded: "central is shedding load (429/503) — backing off; nothing is lost",
    timeout: "central is not answering in time (slow or overloaded)",
    unreachable: "central is unreachable (down, DNS, or network)",
    auth: "central rejected this agent's credential — re-enrol or check the fingerprint binding",
    error: "failing"
  };
  function syncSummary(sync) {
    var ch = (sync && sync.channels) || {};
    var worst = null;
    SYNC_CHANNELS.forEach(function (c) {
      var row = ch[c[0]];
      if (row && !row.ok && row.failures > 0) {
        var rank = { auth: 3, unreachable: 2, timeout: 2, overloaded: 1, maintenance: 1, error: 1 }[row.class] || 1;
        if (!worst || rank > worst.rank) worst = { rank: rank, cls: row.class, name: c[1], row: row };
      }
    });
    return worst;
  }
  function fmtAgo(sec) {
    if (sec === undefined || sec === null) return "";
    if (sec < 90) return sec + " s ago";
    if (sec < 5400) return Math.round(sec / 60) + " min ago";
    if (sec < 172800) return Math.round(sec / 3600) + " h ago";
    return Math.round(sec / 86400) + " d ago";
  }
  function renderSyncSection(dl, s) {
    kvSection(dl, "Sync with central");
    var sync = s.sync || {};
    var ch = sync.channels || {};
    if (sync.central_maintenance) kvRow(dl, "Central", "MAINTENANCE MODE — replication push is held until central clears it; scanning continues");
    if (sync.suspended) kvRow(dl, "Central", "this agent is SUSPENDED by central — scanning and replication are paused");
    var worst = syncSummary(sync);
    kvRow(dl, "Overall", worst
      ? ("DEGRADED — " + (SYNC_CLASS_TEXT[worst.cls] || "failing") + " (" + worst.name + ")")
      : (Object.keys(ch).length ? "OK — every channel's last attempt succeeded" : "no contact recorded yet (daemon just started?)"));
    SYNC_CHANNELS.forEach(function (c) {
      var row = ch[c[0]];
      if (!row) { kvRow(dl, c[1], "not run yet"); return; }
      var text;
      if (row.ok) {
        text = "ok — last success " + fmtAgo(row.since_success_s) + (row.last_success_at ? " (" + fmtMtime(row.last_success_at) + ")" : "");
      } else {
        text = "FAILING ×" + row.failures + " — " + (SYNC_CLASS_TEXT[row.class] || "error");
        if (row.retry_in_s !== undefined) text += "; retry in " + row.retry_in_s + " s (backoff " + row.backoff_s + " s)";
        else if (row.backoff_s) text += "; backoff " + row.backoff_s + " s";
        text += "; last success " + (row.since_success_s !== undefined ? fmtAgo(row.since_success_s) : "never");
        if (row.last_error) text += "\n" + row.last_error;
      }
      kvRow(dl, c[1], text);
    });
    if (s.activity && s.activity.outbox_pending > 0 && worst) {
      kvRow(dl, "Backpressure", s.activity.outbox_pending + " change(s) queued durably on this machine; they drain automatically once central answers again");
    }
    renderSyncChip(worst, sync);
  }
  function renderSyncChip(worst, sync) {
    var chip = document.getElementById("sync-chip");
    if (!chip) return;
    chip.hidden = false;
    chip.className = "chip";
    if (sync && sync.central_maintenance) { chip.classList.add("chip-warn"); chip.textContent = "central: maintenance"; return; }
    if (!worst) { chip.classList.add("chip-ok"); chip.textContent = "central: ok"; return; }
    chip.classList.add(worst.cls === "auth" || worst.cls === "unreachable" ? "chip-bad" : "chip-warn");
    chip.textContent = "central: " + (worst.cls === "overloaded" ? "backing off (overloaded)" : worst.cls === "timeout" ? "slow / timing out" : worst.cls);
  }

  // ---- Status: inventory configuration + last run (2026-08-25) --------------
  function renderInventorySection(dl, s) {
    kvSection(dl, "Host inventory (configured on central)");
    var ic = s.inventory_config;
    if (!ic) {
      kvRow(dl, "Configuration", "none delivered — no group this agent belongs to has an Inventory block (central console → group settings → Inventory)");
    } else {
      kvRow(dl, "Enabled (schedule)", ic.enabled ? "yes" : "no — the schedule is off; manual runs still work");
      kvRow(dl, "Collectors", (ic.collectors || []).join(", ") || "none");
      kvRow(dl, "Schedule", ic.schedule_cron
        ? ic.schedule_cron + " (" + (ic.schedule_tz === "agent" ? "this agent's local time" : ic.schedule_tz || "UTC") + ", evaluated by central)"
        : "none — manual runs only");
      var where = [];
      if (ic.inherit_scan_paths || (!(ic.paths || []).length && !ic.preset)) where.push("this agent's scan roots");
      if ((ic.paths || []).length) where.push((ic.paths || []).join(", "));
      if (ic.preset) where.push("preset " + ic.preset);
      kvRow(dl, "Walks", where.join(" + "));
      kvRow(dl, "Max entries per run", ic.max_entries ? Number(ic.max_entries).toLocaleString() : "100,000 (agent default)");
      if (ic.permissions) {
        var pm = ic.permissions;
        kvRow(dl, "Permissions collector", (pm.enabled ? "enabled" : "configured, disabled") +
          (pm.include_inherited ? ", inherited ACEs included" : ", explicit ACEs only") +
          (pm.exclude_well_known === false ? ", well-known principals included" : ""));
      }
    }
    var last = s.inventory_last;
    if (!last) {
      kvRow(dl, "Last run", "none on this daemon yet");
      return;
    }
    var sum = last.summary || {};
    var line = String(last.status || "").toUpperCase();
    if (last.started_at) line += " — started " + fmtMtime(last.started_at);
    if (sum.entries !== undefined) line += "; " + Number(sum.entries).toLocaleString() + " entries" + (sum.entries_capped ? " (CAPPED — raise max entries)" : "");
    if (sum.denied) line += ", " + sum.denied + " access denied";
    if (last.delivery) line += "; result " + last.delivery + (last.blob_bytes ? " (" + fmtSize(last.blob_bytes) + ")" : "");
    if (last.error) line += "\n" + last.error;
    kvRow(dl, "Last run", line);
    if (sum.collectors_run) kvRow(dl, "Last run collectors", (sum.collectors_run || []).join(", "));
    if ((sum.collector_errors || []).length) kvRow(dl, "Last run collector errors", sum.collector_errors.join("; "));
  }

  // ---- Status: policy keys that were never displayed (2026-08-25) ----------
  function renderPolicyExtras(dl, s) {
    var px = s.policy_extra;
    if (!px) return;
    var pv = s.policy || {};
    kvSection(dl, "Policy (from central) — limits & sync");
    kvRow(dl, "Catalog read-only locally", px.read_only ? "yes (invariant)" : "no");
    kvRow(dl, "Offline grace", px.offline_grace_seconds ? px.offline_grace_seconds + " s" : "default") +
      (pv.grace_expires_at ? " — cached policy valid until " + fmtMtime(pv.grace_expires_at) : "");
    if (pv.grace_expires_at) kvRow(dl, "Policy cache expires", fmtMtime(pv.grace_expires_at));
    kvRow(dl, "Upload rate cap", px.upload_rate_bytes_per_sec ? fmtSize(px.upload_rate_bytes_per_sec) + "/s" : "unlimited");
    kvRow(dl, "Poll interval", px.poll_interval_seconds ? px.poll_interval_seconds + " s" : "default");
    kvRow(dl, "Reconcile interval", px.reconcile_interval_seconds ? px.reconcile_interval_seconds + " s" : "default");
    kvRow(dl, "Update-manifest poll", px.update_poll_interval_seconds ? px.update_poll_interval_seconds + " s" : "default (6 h)");
    kvRow(dl, "Watch mode", px.watch_mode_set ? (px.watch_mode ? "on" : "off") : "not set");
    kvRow(dl, "Content-hash size cap", px.content_hash_max_bytes ? fmtSize(px.content_hash_max_bytes) : "default");
    kvRow(dl, "Include globs", (px.include_globs || []).join(", ") || "none (everything under the roots)");
    kvRow(dl, "EXIF extraction", px.extract_exif_set ? (px.extract_exif ? "on" : "off") : "not set (off)");
    kvRow(dl, "Taxonomy version", px.taxonomy_version !== null && px.taxonomy_version !== undefined ? px.taxonomy_version : "baked-in seed");
  }

  // ---- Status: logging (2026-08-25) -------------------------------------------
  function renderLoggingSection(dl, s) {
    kvSection(dl, "Logging");
    var lg = s.logging || {};
    kvRow(dl, "Log level", (lg.level || s.log_level || "info") + "  (" + (lg.level_source || "default") + ")");
    if (lg.file_sink) {
      kvRow(dl, "Log files", lg.dir);
      kvRow(dl, "Rotation", lg.rotation);
    } else {
      kvRow(dl, "Log files", "none — this run logs to stderr only (a service install writes <data dir>/logs; set FILEARR_AGENT_LOG_DIR or the sidecar log_dir to force a file)");
    }
    var sd = s.sidecar || {};
    if (sd.log_dir) kvRow(dl, "Configured log dir (sidecar)", sd.log_dir);
  }

  function loadStatusPanel() {
    var errBox2 = document.getElementById("status-error");
    fetch("/api/settings", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (s) {
        errBox2.hidden = true;
        renderRoots(s.roots);
        var dl = document.getElementById("status-list");
        dl.textContent = "";
        kvSection(dl, "Activity");
        var act = s.activity || {};
        var scanSt = act.scan;
        if (scanSt) {
          var scanLine = (scanSt.running ? "RUNNING" : (scanSt.status || "idle")) +
            " — " + (scanSt.root || "") +
            "  seen=" + (scanSt.seen || 0) +
            " new=" + (scanSt.new || 0) +
            " changed=" + (scanSt.changed || 0) +
            (scanSt.updated_at ? "  (as of " + fmtMtime(scanSt.updated_at) + ")" : "");
          kvRow(dl, scanSt.running ? "Scan (running)" : "Last scan", scanLine);
        } else {
          kvRow(dl, "Last scan", "no scan recorded yet");
        }
        kvRow(dl, "Replication backlog",
          act.outbox_pending === undefined ? "—"
            : act.outbox_pending === 0 ? "0 (fully replicated)"
            : act.outbox_pending + " change(s) waiting to reach central");
        renderSyncSection(dl, s);
        renderInventorySection(dl, s);
        kvSection(dl, "Identity");
        kvRow(dl, "Agent id", s.agent_id);
        kvRow(dl, "Agent version", s.agent_version);
        kvRow(dl, "Central", s.central_url);
        kvRow(dl, "Data dir", s.data_dir);
        kvSection(dl, "Scanning");
        var sc = s.scan || {};
        kvRow(dl, "Roots", (sc.roots || []).join(", ") || s.scan_roots_env);
        kvRow(dl, "Presets", (sc.presets || []).join(", "));
        kvRow(dl, "Exclude globs", (sc.exclude_globs || []).join(", "));
        kvRow(dl, "Categories", (sc.enabled_categories || []).join(", "));
        kvRow(dl, "Share map", s.share_map);
        // Malformed entries are skipped by the resolver and only ever logged;
        // showing them here is how a typo stops being invisible.
        var rejects = s.share_map_rejects || [];
        if (rejects.length) {
          kvRow(dl, "Share map rejected", rejects.map(function (rj) {
            return rj.entry + " (" + rj.source + ")";
          }).join("  ·  ") + " — skipped as malformed, so those paths report no share location");
        }
        kvRow(dl, "ffmpeg available", s.ffmpeg ? "yes" : "no (video thumbs skipped)");
        kvSection(dl, "Extraction");
        var caps = s.capabilities || {};
        var tools = s.tools || {};
        var ex = s.extract || {};
        var eff = ex.effective || {};
        var src = ex.source || {};
        // Each effective value carries its source, because "is this central's
        // setting or a default?" is the first question an operator has.
        function exRow(label, key, text) {
          kvRow(dl, label, text + "  (" + (src[key] || "default") + ")");
        }
        exRow("Extraction enabled", "extract_enabled", eff.extract_enabled ? "yes" : "no");
        exRow("Document body text", "extract_body_text", eff.extract_body_text ? "yes" : "no");
        exRow("OCR images", "extract_ocr", eff.extract_ocr ? "yes" : "no");
        exRow("Max file size", "extract_max_bytes", fmtSize(eff.extract_max_bytes));
        kvRow(dl, "Extractable here", (caps.formats || []).join(", ") || "—");
        kvRow(dl, "Extract schema", caps.extract_schema);
        // The tool matrix IS the capability matrix: an operator upgrades this
        // agent by installing a binary, not by swapping the build.
        //
        // One row per tool, with the VERSION and the resolved PATH (2026-08-11).
        // This used to be a single "exiftool: no, ffmpeg: yes, …" line, which
        // answers whether a capability runs here and nothing else. The person
        // reading this page is standing at the machine, usually having just
        // installed something, and their next two questions are always "which
        // version did it get?" and "is that the copy the service will run?" —
        // the second one especially on Windows, where a box can easily have
        // three exiftools and the service deliberately ignores the ones in a
        // user profile.
        var hostTools = s.host_tools;
        if (!hostTools) {
          // Older agent binary against this page (a partial upgrade): fall back
          // to the boolean map rather than showing nothing.
          hostTools = Object.keys(tools).sort().map(function (t) {
            return { name: t, present: !!tools[t] };
          });
        }
        if (!hostTools.length) {
          kvRow(dl, "Host tools", "—");
        }
        hostTools.forEach(function (t) {
          var text;
          if (!t.present) {
            // Never a blank and never a bare "no": say what it means.
            text = "not installed";
          } else {
            text = t.version || "installed, version unknown";
            text += t.path ? "  ·  " + t.path : "  ·  path unknown";
          }
          kvRow(dl, "Tool: " + t.name, text);
        });
        var ignored = ex.ignored_settings || [];
        if (!ignored.length) {
          kvRow(dl, "Ignored settings", "none — every policy setting applies here");
        } else {
          ignored.forEach(function (it) {
            kvRow(dl, "Ignored: " + it.key, it.reason);
          });
        }
        kvSection(dl, "Policy (from central)");
        var pv = s.policy || {};
        kvRow(dl, "Web UI enabled", pv.web_ui_enabled ? "yes" : "no");
        kvRow(dl, "Auth required", pv.auth_required ? "yes" : "no");
        kvRow(dl, "Local query API", pv.local_access_enabled ? "yes" : "no");
        kvRow(dl, "Policy version", pv.version);
        kvRow(dl, "Policy stale", pv.stale ? "YES (past offline grace)" : "no");
        kvRow(dl, "Path scope", (pv.path_scope || []).join(" OR ") || "unrestricted");
        renderPolicyExtras(dl, s);
        kvSection(dl, "This process");
        kvRow(dl, "Web bind", s.web_addr + (s.web_remote ? " (remote access enabled)" : " (loopback only)"));
        kvRow(dl, "Self-update", s.self_update ? "enabled" : "off (image pulls are the update path)");
        var sd = s.sidecar || {};
        if (sd.agent_name) kvRow(dl, "Configured name", sd.agent_name);
        if (sd.config_group_names && sd.config_group_names.length)
          kvRow(dl, "Configured groups", sd.config_group_names.join(", "));
        if (sd.ffmpeg_path) kvRow(dl, "ffmpeg path (configured)", sd.ffmpeg_path);
        renderLoggingSection(dl, s);
      })
      .catch(function (e) {
        errBox2.hidden = false;
        errBox2.textContent = "Could not load settings: " + e.message;
      });
  }

  // ---- controls tab ---------------------------------------------------------
  // Agent SELF-ADMINISTRATION only. Every control renders disabled with an
  // explicit reason when it is not usable: either central has not granted the
  // permission, or central explicitly set that key and owns it (a local edit
  // would be overwritten on the next policy poll, so it is refused rather than
  // silently reverted).

  var ctlState = null;
  var ctlBusy = false;

  function ctlEl(id) { return document.getElementById(id); }

  function ctlShowError(msg) {
    var box = ctlEl("ctl-error");
    box.hidden = !msg;
    box.textContent = msg || "";
  }
  function ctlShowNotice(msg) {
    var box = ctlEl("ctl-notice");
    box.hidden = !msg;
    box.textContent = msg || "";
  }

  // ctlDisable disables a control and states WHY in its tooltip — a greyed-out
  // button with no explanation is the thing this page must never ship.
  function ctlDisable(el, reason) {
    if (!el) return;
    el.disabled = !!reason;
    el.title = reason || "";
    if (el.classList) el.classList.toggle("is-managed", !!reason);
  }

  // ctlPost issues one control action. Errors carry the agent's JSON envelope,
  // whose message already names the policy key or the owning document.
  function ctlPost(path, body) {
    if (ctlBusy) return Promise.resolve(null);
    ctlBusy = true;
    ctlShowError("");
    return fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) {
          var msg = d && d.error ? d.error : "HTTP " + r.status;
          if (r.status === 401) {
            msg = "Signed out. Open the tokenized http://127.0.0.1:PORT/?token=… URL " +
              "from the agent log — scan controls always require the bootstrap token, " +
              "even when reads are open. On Windows, the tray icon opens this page " +
              "signed in: choose Open settings.";
          }
          throw new Error(msg);
        }
        return d;
      });
    }).catch(function (e) {
      ctlShowError(e.message);
      return null;
    }).then(function (d) {
      ctlBusy = false;
      return loadControls().then(function () { return d; });
    });
  }

  function ctlScanStateText(s) {
    if (s.central_suspended) return "SUSPENDED by central — scanning and replication are paused.";
    if (s.local_paused) return "PAUSED locally — scanning is stopped on this machine.";
    if (s.scan_running) return "Scanning now.";
    return "Scanning is active (idle between scheduled runs).";
  }

  function renderControls(s) {
    ctlState = s;
    var perms = s.permissions || {};
    var managed = s.managed || {};

    // --- scanning ---
    ctlEl("ctl-scan-state").textContent = ctlScanStateText(s);
    var scanWhy = "";
    if (!s.available) {
      scanWhy = "This agent build does not expose local controls.";
    } else if (!perms.scan) {
      scanWhy = "Central policy does not allow scan control from this UI " +
        "(local_scan_control is off). Ask an admin to enable it in the console.";
    }
    var noScanPerm = scanWhy || "";
    ctlDisable(ctlEl("ctl-pause"), noScanPerm || (s.local_paused ? "already paused locally" : "")
      || (s.central_suspended ? "already suspended by central" : ""));
    // A central suspend is deliberately NOT resumable here: a local operator
    // must not be able to defeat the fleet control.
    ctlDisable(ctlEl("ctl-resume"), noScanPerm ||
      (s.central_suspended && !s.local_paused
        ? "suspended by central — resume it from the central console"
        : (!s.local_paused ? "not paused locally" : "")));
    ctlDisable(ctlEl("ctl-scan-now"), noScanPerm ||
      (s.central_suspended ? "suspended by central" : "") ||
      (s.local_paused ? "paused locally — resume first" : "") ||
      (s.scan_running ? "a scan is already running" : "") ||
      (s.no_folders ? "no folders are set up" : ""));
    if (s.central_suspended && perms.scan) {
      scanWhy = scanWhy || "This agent is suspended by central. A local resume cannot lift " +
        "that — resume it from the central console.";
    }
    ctlEl("ctl-scan-why").textContent = scanWhy;

    // --- host inventory (2026-08-25) ---
    ctlDisable(ctlEl("ctl-inventory-now"), noScanPerm ||
      (s.central_suspended ? "suspended by central" : ""));
    ctlEl("ctl-inv-why").textContent = noScanPerm
      ? "Central policy does not allow triggering work from this UI (local_scan_control is off)."
      : "";
    loadInventoryState();

    // --- schedule ---
    var fields = [
      { key: "scan_cron", input: "ctl-cron", src: "ctl-cron-src", value: s.local_scan_cron || "", eff: s.scan_cron, effSrc: s.scan_cron_source },
      { key: "scan_interval_seconds", input: "ctl-interval", src: "ctl-interval-src", value: s.local_scan_interval_seconds || "", eff: s.scan_interval_seconds, effSrc: s.scan_interval_seconds_source },
      { key: "scan_on_start", input: "ctl-onstart", src: "ctl-onstart-src", value: s.local_scan_on_start, eff: s.scan_on_start, effSrc: s.scan_on_start_source }
    ];
    var anyEditable = false;
    fields.forEach(function (f) {
      var input = ctlEl(f.input);
      var reason = "";
      if (!s.available) reason = "This agent build does not expose local controls.";
      else if (!perms.schedule) reason = "Central policy does not allow schedule editing from this UI (local_schedule_control is off).";
      else if (managed[f.key]) reason = "Managed by central (" + managed[f.key] + ") — edit it there.";
      else anyEditable = true;
      ctlDisable(input, reason);
      if (input.type === "checkbox") {
        input.checked = managed[f.key] || !perms.schedule ? !!f.eff : (s.local_scan_on_start_set ? !!f.value : !!f.eff);
      } else if (document.activeElement !== input) {
        input.value = managed[f.key] || !perms.schedule ? (f.eff === 0 ? "" : (f.eff || "")) : (f.value || "");
      }
      var srcText;
      if (managed[f.key]) srcText = "managed by central · " + managed[f.key];
      else srcText = "in effect: " + (f.eff === "" || f.eff === 0 || f.eff === false ? "not scheduled" : f.eff) +
        " (from " + (f.effSrc || "default") + ")";
      ctlEl(f.src).textContent = srcText;
    });
    ctlDisable(ctlEl("ctl-schedule-save"), anyEditable ? "" :
      (!perms.schedule
        ? "Central policy does not allow schedule editing from this UI (local_schedule_control is off)."
        : "Every schedule key is managed by central — edit them in the console."));
    ctlDisable(ctlEl("ctl-schedule-clear"), anyEditable ? "" :
      (!perms.schedule
        ? "Central policy does not allow schedule editing from this UI (local_schedule_control is off)."
        : "Every schedule key is managed by central — edit them in the console."));

    // --- roots ---
    var rootsReason = "";
    if (!s.available) rootsReason = "This agent build does not expose local controls.";
    else if (!perms.roots) rootsReason = "Central policy does not allow root editing from this UI (local_roots_control is off).";
    else if (s.roots_managed_by) rootsReason = "Scan roots are derived centrally (" + s.roots_managed_by + ") — change the selection there.";
    ctlDisable(ctlEl("ctl-root-new"), rootsReason);
    ctlDisable(ctlEl("ctl-root-new-share"), rootsReason);
    ctlDisable(ctlEl("ctl-root-add"), rootsReason);
    ctlEl("ctl-roots-why").textContent = rootsReason ||
      "Removing a root stops future scans of it; already-indexed items are left alone " +
      "(tombstoning stays the scan's job, so nothing is mass-deleted from central).";

    // Malformed share-map entries, verbatim. They are skipped by the resolver
    // (hints are best-effort) and would otherwise exist only in a log line.
    var badBox = ctlEl("ctl-share-bad");
    var rejects = s.share_map_rejects || [];
    badBox.textContent = "";
    badBox.hidden = rejects.length === 0;
    if (rejects.length) {
      badBox.textContent = "Skipped " + rejects.length + " malformed share-map " +
        (rejects.length === 1 ? "entry" : "entries") + ": " +
        rejects.map(function (rj) { return rj.entry + " (from " + rj.source + ")"; }).join("  ·  ") +
        " — those paths report no network location. Expected localpath=smb://host/share, " +
        "localpath=\\\\host\\share or localpath=nfs://host/export.";
    }

    var tbody = ctlEl("ctl-roots-body");
    tbody.textContent = "";
    var roots = s.roots || [];
    var shareByPath = {};
    (s.share_roots || []).forEach(function (sr) { shareByPath[sr.path] = sr; });
    ctlEl("ctl-roots-empty").hidden = roots.length > 0;
    ctlEl("ctl-roots-table").hidden = roots.length === 0;
    roots.forEach(function (p) {
      var sr = shareByPath[p] || {};
      var tr = document.createElement("tr");
      var tdP = document.createElement("td");
      tdP.textContent = p;
      tr.appendChild(tdP);

      // --- share mapping cell ---
      // The environment owns a path it maps: the field renders read-only with
      // the variable named, because a value saved here would never be used.
      // Root editing permission still gates everything (share mappings ride the
      // same local_roots_control grant).
      var tdS = document.createElement("td");
      var field = document.createElement("div");
      field.className = "ctl-field";
      var envOwned = !!sr.env_value;
      var shareReason = "";
      if (!s.available) shareReason = "This agent build does not expose local controls.";
      else if (!perms.roots) shareReason = "Central policy does not allow editing this from the local UI (local_roots_control is off).";
      else if (envOwned) shareReason = "Set by this machine's environment (FILEARR_AGENT_SHARE_MAP) — " +
        "change it where this agent is deployed; a value saved here would never be used.";
      var input = document.createElement("input");
      input.type = "text";
      input.spellcheck = false;
      input.placeholder = "no share mapping";
      input.value = sr.env_value || sr.local_value || "";
      ctlDisable(input, shareReason);
      field.appendChild(input);
      var save = document.createElement("button");
      save.type = "button";
      save.className = "btn";
      save.textContent = "Save";
      ctlDisable(save, shareReason);
      save.addEventListener("click", function () {
        ctlPost("/api/control/roots", {
          action: "set-share", path: p, location: input.value.trim()
        });
      });
      field.appendChild(save);
      tdS.appendChild(field);

      // Provenance line: what a file under this root actually reports today,
      // and which layer said so — or the explicit "no share mapping" state.
      var src = document.createElement("div");
      src.className = "ctl-src";
      if (sr.location) {
        src.textContent = "resolves to " + sr.location +
          " (from " + (sr.source || "unknown") + ")" +
          (sr.inherited_from ? " — mapping is on the parent path " + sr.inherited_from : "") +
          (sr.superseded ? " · a mapping saved here is superseded by the environment" : "");
      } else if (sr.ambiguous) {
        src.textContent = "two shares cover this root equally — no location is reported rather than guess one";
      } else {
        src.textContent = "no share mapping — items under this root carry no network location";
      }
      tdS.appendChild(src);
      tr.appendChild(tdS);

      var tdB = document.createElement("td");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn";
      btn.textContent = "Remove";
      ctlDisable(btn, rootsReason);
      btn.addEventListener("click", function () {
        ctlPost("/api/control/roots", { action: "remove", path: p });
      });
      tdB.appendChild(btn);
      tr.appendChild(tdB);
      tbody.appendChild(tr);
    });
  }

  function loadControls() {
    return fetch("/api/control", { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (s) { renderControls(s); })
      .catch(function (e) { ctlShowError("Could not load controls: " + e.message); });
  }

  // The running/last inventory run, from the same settings snapshot the
  // Status tab renders (inventory-status.json written by the command poller).
  function loadInventoryState() {
    fetch("/api/settings", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (st) {
        var el = ctlEl("ctl-inv-state");
        if (!el) return;
        var last = st && st.inventory_last;
        var ic = st && st.inventory_config;
        var cfgText = ic
          ? ((ic.collectors || []).join(", ") || "no collectors") + " over " +
            ((ic.paths || []).length ? (ic.paths || []).join(", ") : (ic.preset ? "preset " + ic.preset : "this agent's scan roots"))
          : "no inventory block delivered yet — the run uses whatever central resolves for this agent";
        if (!last) { el.textContent = "Configured: " + cfgText + ". No run on this daemon yet."; return; }
        var sum = last.summary || {};
        el.textContent = "Configured: " + cfgText + ". Last run " + String(last.status || "").toUpperCase() +
          (last.started_at ? " (started " + fmtMtime(last.started_at) + ")" : "") +
          (sum.entries !== undefined ? ", " + Number(sum.entries).toLocaleString() + " entries" + (sum.entries_capped ? " — CAPPED" : "") : "") +
          (last.error ? " — " + last.error : "");
      })
      .catch(function () { /* the Status tab shows the error */ });
  }

  var controlsWired = false;
  function initControls() {
    if (!controlsWired) {
      controlsWired = true;
      ctlEl("ctl-pause").addEventListener("click", function () {
        ctlPost("/api/control/pause", { paused: true });
      });
      ctlEl("ctl-resume").addEventListener("click", function () {
        ctlShowNotice("");
        ctlPost("/api/control/pause", { paused: false }).then(function (d) {
          if (d && d.still_paused_by_central) ctlShowNotice(d.notice);
        });
      });
      ctlEl("ctl-scan-now").addEventListener("click", function () {
        ctlPost("/api/control/scan-now", {});
      });
      ctlEl("ctl-inventory-now").addEventListener("click", function () {
        ctlShowNotice("");
        ctlPost("/api/control/inventory-now", {}).then(function (d) {
          if (d && d.queued) {
            ctlShowNotice("Inventory run queued on central" + (d.command_id ? " (command " + d.command_id + ")" : "") +
              " — this agent picks it up on its next command poll (about a minute). Progress appears on the Status tab.");
            loadInventoryState();
          }
        });
      });
      ctlEl("ctl-schedule-save").addEventListener("click", function () {
        var body = {}, clear = [];
        var managed = (ctlState && ctlState.managed) || {};
        if (!managed.scan_cron) {
          var cron = ctlEl("ctl-cron").value.trim();
          if (cron) body.scan_cron = cron; else clear.push("scan_cron");
        }
        if (!managed.scan_interval_seconds) {
          var iv = ctlEl("ctl-interval").value.trim();
          if (iv) body.scan_interval_seconds = Number(iv); else clear.push("scan_interval_seconds");
        }
        if (!managed.scan_on_start) body.scan_on_start = ctlEl("ctl-onstart").checked;
        if (clear.length) body.clear = clear;
        ctlPost("/api/control/schedule", body);
      });
      ctlEl("ctl-schedule-clear").addEventListener("click", function () {
        var managed = (ctlState && ctlState.managed) || {};
        var clear = ["scan_cron", "scan_interval_seconds", "scan_on_start"].filter(function (k) {
          return !managed[k];
        });
        if (!clear.length) return;
        ctlPost("/api/control/schedule", { clear: clear });
      });
      ctlEl("ctl-root-add").addEventListener("click", function () {
        var p = ctlEl("ctl-root-new").value.trim();
        if (!p) return;
        var body = { action: "add", path: p };
        // Only send "location" when one was typed: an absent key means "leave
        // the mapping alone", an empty string means "clear it".
        var loc = ctlEl("ctl-root-new-share").value.trim();
        if (loc) body.location = loc;
        ctlPost("/api/control/roots", body).then(function (d) {
          if (d) {
            ctlEl("ctl-root-new").value = "";
            ctlEl("ctl-root-new-share").value = "";
          }
        });
      });
    }
    loadControls();
  }

  // ---- logs tab -------------------------------------------------------------

  var lastLogLines = [];

  // parseLogLine splits one rendered line into {time, level, msg, details}.
  // slog text: time=… level=… msg=… k=v…  (values may be double-quoted with \" escapes)
  // entrypoint: 2026-07-27T05:00:00Z [entrypoint] message…
  function parseLogLine(line) {
    if (line.slice(0, 5) === "time=") {
      var re = /([A-Za-z_][\w.]*)=("(?:[^"\\]|\\.)*"|\S+)/g;
      var out = { time: "", level: "", msg: "", details: "" };
      var extras = [];
      var m;
      while ((m = re.exec(line)) !== null) {
        var key = m[1], val = m[2];
        if (val.charAt(0) === '"') {
          try { val = JSON.parse(val); } catch (e) { val = val.slice(1, -1); }
        }
        if (key === "time") out.time = val;
        else if (key === "level") out.level = val;
        else if (key === "msg") out.msg = val;
        else extras.push(key + "=" + val);
      }
      out.details = extras.join("  ");
      return out;
    }
    var em = line.match(/^(\d{4}-\d{2}-\d{2}T[\d:.]+Z?)\s+(\[[^\]]+\])?\s*(.*)$/);
    if (em) {
      return { time: em[1], level: "INFO", msg: em[3] || "", details: em[2] || "" };
    }
    return { time: "", level: "", msg: line, details: "" };
  }

  function renderLogs(lines) {
    var tbody = document.getElementById("log-body");
    var wrap = document.querySelector(".loglines-wrap");
    var pre = document.getElementById("log-lines");
    var raw = document.getElementById("log-raw").checked;
    pre.hidden = !raw;
    wrap.hidden = raw;
    if (raw) {
      var stickR = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
      pre.textContent = lines.join("\n");
      if (stickR) pre.scrollTop = pre.scrollHeight;
      return;
    }
    var stick = wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 8;
    tbody.textContent = "";
    var frag = document.createDocumentFragment();
    lines.forEach(function (line) {
      var p = parseLogLine(line);
      var tr = document.createElement("tr");
      var tdT = document.createElement("td");
      tdT.className = "log-time";
      tdT.textContent = p.time ? fmtMtime(p.time) : "";
      tr.appendChild(tdT);
      var tdL = document.createElement("td");
      var lv = (p.level || "").toUpperCase();
      tdL.className = "log-level level-" + lv.toLowerCase().replace("+", "");
      tdL.textContent = lv;
      tr.appendChild(tdL);
      var tdM = document.createElement("td");
      tdM.className = "log-msg";
      tdM.textContent = p.msg;
      tr.appendChild(tdM);
      var tdD = document.createElement("td");
      tdD.className = "log-details";
      tdD.textContent = p.details;
      tdD.title = p.details;
      tr.appendChild(tdD);
      frag.appendChild(tr);
    });
    tbody.appendChild(frag);
    if (stick) wrap.scrollTop = wrap.scrollHeight;
  }

  function loadLogs() {
    var errBox3 = document.getElementById("logs-error");
    var sel = document.getElementById("log-limit");
    var limit = sel ? sel.value : "500";
    fetch("/api/logs?limit=" + encodeURIComponent(limit), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (d) {
        errBox3.hidden = true;
        lastLogLines = d.lines || [];
        document.getElementById("log-count").textContent = String(lastLogLines.length);
        renderLogs(lastLogLines);
      })
      .catch(function (e) {
        errBox3.hidden = false;
        errBox3.textContent = "Could not load logs: " + e.message;
      });
  }
  document.getElementById("log-limit").addEventListener("change", loadLogs);
  document.getElementById("log-raw").addEventListener("change", function () { renderLogs(lastLogLines); });
  document.getElementById("log-export").addEventListener("click", function () {
    downloadText("filearr-agent-" + stamp() + ".log", lastLogLines.join("\n") + "\n", "text/plain");
  });
  document.getElementById("log-export-csv").addEventListener("click", function () {
    var rows = lastLogLines.map(function (l) {
      var p = parseLogLine(l);
      return [p.time, p.level, p.msg, p.details];
    });
    downloadText("filearr-agent-logs-" + stamp() + ".csv",
      toCSV(["time", "level", "message", "details"], rows), "text/csv");
  });

  // ---- reports tab ----------------------------------------------------------

  var rptSpecs = null;
  var rptState = { id: "", offset: 0, limit: 100, total: 0 };

  function initReports() {
    if (rptSpecs) { loadReport(); return; }
    fetch("api/reports", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (d) {
        rptSpecs = d.reports || [];
        var sel = document.getElementById("rpt-select");
        sel.textContent = "";
        rptSpecs.forEach(function (s) {
          var o = document.createElement("option");
          o.value = s.id;
          o.textContent = s.title;
          sel.appendChild(o);
        });
        if (rptSpecs.length) {
          rptState.id = rptSpecs[0].id;
          loadReport();
        }
      })
      .catch(function (e) { rptError("Could not load reports: " + e.message); });
  }

  function rptError(msg) {
    var eb = document.getElementById("rpt-error");
    eb.hidden = false;
    eb.textContent = msg;
  }

  function specFor(id) {
    for (var i = 0; i < (rptSpecs || []).length; i++) {
      if (rptSpecs[i].id === id) return rptSpecs[i];
    }
    return null;
  }

  function loadReport() {
    var eb = document.getElementById("rpt-error");
    eb.hidden = true;
    var spec = specFor(rptState.id);
    document.getElementById("rpt-desc").textContent = spec ? spec.description : "";
    document.getElementById("rpt-page").textContent =
      "Computing… first load on a large index can take a while; later pages are instant.";
    fetch("api/reports/" + encodeURIComponent(rptState.id) +
      "?limit=" + rptState.limit + "&offset=" + rptState.offset, { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(renderReport)
      .catch(function (e) {
        document.getElementById("rpt-page").textContent = "";
        rptError("Report failed: " + e.message);
      });
  }

  function renderReport(page) {
    rptState.total = page.total;
    var spec = page.spec;
    var head = document.getElementById("rpt-head");
    var tbody = document.getElementById("rpt-body");
    var table = document.getElementById("rpt-table");
    var byteCols = {};
    (spec.byte_cols || []).forEach(function (c) { byteCols[c] = true; });

    head.textContent = "";
    var hr = document.createElement("tr");
    spec.columns.forEach(function (c) {
      var th = document.createElement("th");
      th.textContent = c.replace(/_/g, " ");
      if (byteCols[c] || c === "files" || c === "copies" || c === "size") th.className = "num";
      hr.appendChild(th);
    });
    head.appendChild(hr);

    tbody.textContent = "";
    var emptyEl = document.getElementById("rpt-empty");
    if (!page.rows.length) {
      table.hidden = true;
      emptyEl.hidden = false;
    } else {
      table.hidden = false;
      emptyEl.hidden = true;
      var frag = document.createDocumentFragment();
      page.rows.forEach(function (row) {
        var tr = document.createElement("tr");
        row.forEach(function (v, i) {
          var td = document.createElement("td");
          var col = spec.columns[i];
          if (byteCols[col]) {
            td.textContent = fmtSize(v);
            td.className = "num";
          } else if (typeof v === "number") {
            td.textContent = Number(v).toLocaleString();
            td.className = "num";
          } else {
            td.textContent = v === null || v === undefined ? "" : String(v);
            if (col === "path" || col === "sample_path") td.className = "path-cell";
          }
          tr.appendChild(td);
        });
        frag.appendChild(tr);
      });
      tbody.appendChild(frag);
    }

    var lo = rptState.offset + 1;
    var hi = rptState.offset + page.rows.length;
    var label = page.total === 0 ? "0 rows" : lo + "–" + hi + " of " + Number(page.total).toLocaleString();
    if (page.capped) label += "+ (capped)";
    if (page.computed_at) label += " · as of " + fmtMtime(page.computed_at);
    document.getElementById("rpt-page").textContent = label;
    document.getElementById("rpt-prev").disabled = rptState.offset <= 0;
    document.getElementById("rpt-next").disabled = hi >= page.total;
  }

  document.getElementById("rpt-select").addEventListener("change", function (e) {
    rptState.id = e.target.value;
    rptState.offset = 0;
    loadReport();
  });
  document.getElementById("rpt-prev").addEventListener("click", function () {
    rptState.offset = Math.max(0, rptState.offset - rptState.limit);
    loadReport();
  });
  document.getElementById("rpt-next").addEventListener("click", function () {
    rptState.offset += rptState.limit;
    loadReport();
  });
  document.getElementById("rpt-csv").addEventListener("click", function () {
    var spec = specFor(rptState.id);
    if (!spec) return;
    fetch("api/reports/" + encodeURIComponent(rptState.id) + "?limit=10000", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (page) {
        downloadText("filearr-agent-" + rptState.id + "-" + stamp() + ".csv",
          toCSV(spec.columns, page.rows), "text/csv");
      })
      .catch(function (e) { rptError("Export failed: " + e.message); });
  });

  // ---- filter-builder tab ---------------------------------------------------
  // Console-parity rows compiled to the shared query grammar (AND-joined).

  var FIELDS = [
    { id: "text", label: "Text", ops: ["contains"] },
    { id: "kind", label: "Kind", ops: ["is", "is not"] },
    { id: "group", label: "Group", ops: ["is", "is not"] },
    { id: "ext", label: "Extension", ops: ["is", "is not"], hint: "mp4;mkv for multiple" },
    { id: "size", label: "Size", ops: ["=", ">", ">=", "<", "<=", "range"], hint: "e.g. 500M or 1G" },
    { id: "modified", label: "Modified", ops: ["within last", "older than", "after date", "before date", "range"], time: true },
    { id: "created", label: "Created", ops: ["within last", "older than", "after date", "before date", "range"], time: true },
    { id: "path", label: "Path", ops: ["matches"], hint: "glob, e.g. */backups/*" },
    { id: "tag", label: "Tag", ops: ["is", "is not"] },
    { id: "hash", label: "Hash", ops: ["is"], hint: "hex digest (quick or content)" },
    { id: "meta", label: "Metadata", ops: ["=", ">", ">=", "<", "<=", "range"], key: true, hint: "key e.g. height" },
    { id: "cf", label: "Custom field", ops: ["=", ">", ">=", "<", "<=", "range"], key: true, hint: "field name" }
  ];
  var fbConds = [];
  var fbInited = false;
  var fbTimer = null;
  var fbInflight = null;

  function fieldDef(id) {
    for (var i = 0; i < FIELDS.length; i++) if (FIELDS[i].id === id) return FIELDS[i];
    return FIELDS[0];
  }

  function newCond() {
    return { field: "kind", op: "is", key: "", value: "", value2: "" };
  }

  function quoteVal(v) {
    return /\s/.test(v) ? '"' + v + '"' : v;
  }

  // condToken compiles one row to a DSL token, or "" while incomplete.
  function condToken(c) {
    var f = fieldDef(c.field);
    var v = (c.value || "").trim();
    if (!v) return "";
    if (f.id === "text") return quoteVal(v);
    var key = f.id;
    if (f.key) {
      var k = (c.key || "").trim();
      if (!k) return "";
      key = f.id + "." + k;
    }
    var neg = c.op === "is not" ? "-" : "";
    var val;
    switch (c.op) {
      case "is": case "is not": case "matches": val = v; break;
      case "=": val = v; break;
      case ">": case ">=": case "<": case "<=": val = c.op + v; break;
      case "range":
        var v2 = (c.value2 || "").trim();
        if (!v2) return "";
        val = v + ".." + v2;
        break;
      case "within last": val = ">" + v; break;
      case "older than": val = "<" + v; break;
      case "after date": val = ">" + v; break;
      case "before date": val = "<" + v; break;
      default: val = v;
    }
    return neg + key + ":" + quoteVal(val);
  }

  function compileDsl() {
    var parts = [];
    fbConds.forEach(function (c) {
      var t = condToken(c);
      if (t) parts.push(t);
    });
    return parts.join(" ");
  }

  function fbRefresh() {
    var dsl = compileDsl();
    document.getElementById("fb-compiled").textContent = dsl || "(no complete conditions yet)";
    clearTimeout(fbTimer);
    fbTimer = setTimeout(function () { fbPreview(dsl); }, 300);
  }

  function fbPreview(dsl) {
    var table = document.getElementById("fb-table");
    var emptyEl = document.getElementById("fb-empty");
    var count = document.getElementById("fb-count");
    var eb = document.getElementById("fb-error");
    if (fbInflight) fbInflight.abort();
    if (!dsl) {
      table.hidden = true;
      emptyEl.hidden = true;
      count.textContent = "";
      eb.hidden = true;
      return;
    }
    var ctrl = new AbortController();
    fbInflight = ctrl;
    count.textContent = "searching…";
    fetch("api/query?q=" + encodeURIComponent(dsl) + "&limit=50",
      { credentials: "same-origin", signal: ctrl.signal })
      .then(function (r) { return r.json().then(function (d) { return { status: r.status, data: d }; }); })
      .then(function (r) {
        if (ctrl !== fbInflight) return;
        if (r.status !== 200) {
          eb.hidden = false;
          eb.textContent = r.data && (r.data.reason || r.data.error)
            ? (r.data.error + (r.data.reason ? ": " + r.data.reason : ""))
            : "query failed (HTTP " + r.status + ")";
          table.hidden = true;
          emptyEl.hidden = true;
          count.textContent = "";
          return;
        }
        eb.hidden = true;
        var rows = r.data.rows || [];
        count.textContent = rows.length + (r.data.truncated ? "+" : "") + " match" + (rows.length === 1 ? "" : "es");
        var tbody = document.getElementById("fb-body");
        tbody.textContent = "";
        if (!rows.length) {
          table.hidden = true;
          emptyEl.hidden = false;
          return;
        }
        table.hidden = false;
        emptyEl.hidden = true;
        var frag = document.createDocumentFragment();
        rows.forEach(function (row) {
          var tr = document.createElement("tr");
          var tdK = document.createElement("td");
          tdK.appendChild(kindBadge(row.kind));
          tr.appendChild(tdK);
          var tdN = document.createElement("td");
          tdN.className = "path-cell";
          tdN.textContent = row.filename;
          tdN.title = fullPath(row);
          tr.appendChild(tdN);
          var tdS = document.createElement("td");
          tdS.className = "num";
          tdS.textContent = fmtSize(row.size);
          tr.appendChild(tdS);
          frag.appendChild(tr);
        });
        tbody.appendChild(frag);
      })
      .catch(function (e) {
        if (e && e.name === "AbortError") return;
        eb.hidden = false;
        eb.textContent = "network error: " + (e && e.message ? e.message : e);
      });
  }

  function renderBuilder() {
    var wrap = document.getElementById("fb-rows");
    wrap.textContent = "";
    fbConds.forEach(function (c, idx) {
      var row = document.createElement("div");
      row.className = "fb-row";

      var f = fieldDef(c.field);

      var selF = document.createElement("select");
      FIELDS.forEach(function (fd) {
        var o = document.createElement("option");
        o.value = fd.id;
        o.textContent = fd.label;
        if (fd.id === c.field) o.selected = true;
        selF.appendChild(o);
      });
      selF.addEventListener("change", function () {
        c.field = selF.value;
        var nf = fieldDef(c.field);
        c.op = nf.ops[0];
        c.value = "";
        c.value2 = "";
        renderBuilder();
        fbRefresh();
      });
      row.appendChild(selF);

      if (f.key) {
        var keyIn = document.createElement("input");
        keyIn.type = "text";
        keyIn.className = "fb-key";
        keyIn.placeholder = f.hint || "key";
        keyIn.value = c.key;
        keyIn.addEventListener("input", function () { c.key = keyIn.value; fbRefresh(); });
        row.appendChild(keyIn);
      }

      var selO = document.createElement("select");
      f.ops.forEach(function (op) {
        var o = document.createElement("option");
        o.value = op;
        o.textContent = op;
        if (op === c.op) o.selected = true;
        selO.appendChild(o);
      });
      selO.addEventListener("change", function () { c.op = selO.value; renderBuilder(); fbRefresh(); });
      row.appendChild(selO);

      function valueInput(prop, ph) {
        var inp = document.createElement("input");
        if (f.time && (c.op === "after date" || c.op === "before date" || c.op === "range")) {
          inp.type = "date";
        } else {
          inp.type = "text";
          inp.placeholder = ph;
        }
        inp.className = "fb-value";
        inp.value = c[prop];
        inp.addEventListener("input", function () { c[prop] = inp.value; fbRefresh(); });
        return inp;
      }
      var ph = f.hint || "value";
      if (f.time && (c.op === "within last" || c.op === "older than")) ph = "e.g. 7d (s/m/h/d/w)";
      row.appendChild(valueInput("value", ph));
      if (c.op === "range") {
        var toLbl = document.createElement("span");
        toLbl.className = "fb-to";
        toLbl.textContent = "to";
        row.appendChild(toLbl);
        row.appendChild(valueInput("value2", ph));
      }

      var del = document.createElement("button");
      del.type = "button";
      del.className = "btn fb-del";
      del.textContent = "✕";
      del.setAttribute("aria-label", "Remove condition");
      del.addEventListener("click", function () {
        fbConds.splice(idx, 1);
        renderBuilder();
        fbRefresh();
      });
      row.appendChild(del);

      wrap.appendChild(row);
    });
  }

  function initBuilder() {
    if (fbInited) return;
    fbInited = true;
    fbConds = [newCond()];
    renderBuilder();
    fbRefresh();
    document.getElementById("fb-add").addEventListener("click", function () {
      fbConds.push(newCond());
      renderBuilder();
      fbRefresh();
    });
    document.getElementById("fb-copy").addEventListener("click", function () {
      copyToClipboard(compileDsl(), document.getElementById("fb-copy"));
    });
    document.getElementById("fb-reset").addEventListener("click", function () {
      fbConds = [newCond()];
      renderBuilder();
      fbRefresh();
    });
    document.getElementById("fb-open-search").addEventListener("click", function () {
      var dsl = compileDsl();
      if (!dsl) return;
      selectedKind = "";
      Array.prototype.forEach.call(document.getElementById("chips").children, function (c) {
        c.classList.remove("active");
      });
      qInput.value = dsl;
      showTab("search");
      runSearch();
    });
  }

  // Last: every tab's own code above must be ready.
  openTabFromHash();
})();
