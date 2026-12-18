/* GI PLACE Step 1: "Run existing conditions" for the selected area (backend/step1.py).
 *
 * Inputs: the four Step 1 settings from bmp-config.js ("place:step1-settings") and the committed
 * selection from app.js ("place:selection"). Each result remembers the selection version and the
 * settings it was calculated with:
 *   - settings that differ from the run settings mark the result outdated (kept on the map, labelled);
 *   - a replaced selection removes the result and asks for a new run; clearing removes it;
 *   - a failed or cancelled rerun never relabels earlier results as current;
 *   - only the newest request may update the panel (sequence number + selection version + abort).
 */
(function () {
  "use strict";

  var G = window.giPlace;
  if (!G) return;
  var map = G.map;

  var KEYS = {
    RIPARIAN_BUFFER_FT: "riparian_buffer_ft",
    DRAINAGE_BUFFER_FT: "drainage_buffer_ft",
    TREE_CANOPY_THRESHOLD_PCT: "tree_canopy_threshold_pct",
    STEEP_SLOPE_THRESHOLD_PCT: "steep_slope_threshold_pct"
  };
  var LIST_ORDER = ["riparian", "trees", "recharge", "drainage", "steep", "pervious"];

  var st = {
    sel: null,        // { version, bounds, relation }
    settings: null,   // last valid values, keyed as in bmp-criteria.js
    invalid: [],      // [{ key, message }] typed entries that are not applied
    run: null,        // { seq, controller, settings, selVersion }
    result: null,     // { data, settings, selVersion, notCurrent: null | "failed" | "cancelled" }
    error: null,      // { short, more } (more: full message and request details, shown on demand)
    notice: null,     // "replaced" after the selection changed
    layers: {}        // id -> { on, opacity, overlay } (on/opacity survive reruns)
  };
  var seq = 0;

  // ---------------------------------------------------------------- DOM
  var node = document.createElement("div");
  node.className = "step1-run";
  node.innerHTML =
    '<details class="s1-layers" id="step1-defs"><summary>Six existing-condition layers</summary>' +
    '  <ul class="s1-defs" id="step1-defs-list"><li class="s1-def-loading">Loading layer list…</li></ul></details>' +
    '<div class="step1-actions">' +
    '  <button type="button" class="btn primary" id="step1-run-btn">Run existing conditions</button>' +
    '  <button type="button" class="btn small" id="step1-cancel" hidden>Cancel</button>' +
    '  <button type="button" class="btn small" id="step1-reset" title="Restore the four settings to their defaults">Reset</button>' +
    "</div>" +
    '<p class="hint" id="step1-why"></p>' +
    '<div class="inline-status" id="step1-progress" hidden><span class="spinner" aria-hidden="true"></span>' +
    '<span id="step1-progress-text">Calculating the six layers…</span></div>' +
    '<div class="inline-error s1-error" id="step1-error" role="alert" hidden><span id="step1-error-text"></span>' +
    '  <details class="s1-error-details" id="step1-error-details" hidden><summary>Error details</summary><div id="step1-error-more"></div></details></div>' +
    '<section class="step1-results" id="step1-results" aria-labelledby="step1-results-heading" hidden>' +
    '  <div class="step1-head"><h3 id="step1-results-heading">Existing-condition results</h3><span class="s1-badge" id="step1-badge"></span></div>' +
    '  <p class="step1-state" id="step1-state" aria-live="polite"></p>' +
    '  <dl class="facts step1-meta" id="step1-meta"></dl>' +
    '  <div class="layer-list" id="step1-list"></div>' +
    '  <p class="step1-overlap">Layers overlap, so don\'t add their acreages.</p>' +
    '  <details class="layer-details s1-opacity" id="step1-opacity"><summary>Layer opacity</summary><div id="step1-opacity-body"></div></details>' +
    '  <details class="layer-details" id="step1-details"><summary>Details and data limitations</summary><div id="step1-details-body"></div></details>' +
    "</section>";
  var el = {
    btn: node.querySelector("#step1-run-btn"), cancel: node.querySelector("#step1-cancel"),
    reset: node.querySelector("#step1-reset"),
    why: node.querySelector("#step1-why"), progress: node.querySelector("#step1-progress"),
    progressText: node.querySelector("#step1-progress-text"),
    error: node.querySelector("#step1-error"), errorText: node.querySelector("#step1-error-text"),
    errorDetails: node.querySelector("#step1-error-details"), errorMore: node.querySelector("#step1-error-more"),
    results: node.querySelector("#step1-results"), badge: node.querySelector("#step1-badge"),
    state: node.querySelector("#step1-state"), meta: node.querySelector("#step1-meta"),
    list: node.querySelector("#step1-list"), opacity: node.querySelector("#step1-opacity-body"),
    details: node.querySelector("#step1-details-body"), defs: node.querySelector("#step1-defs-list")
  };

  function esc(v) {
    return String(v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fmt(v) { return Number(v).toLocaleString("en-US", { maximumFractionDigits: 2 }); }
  function pct(f) {
    var p = f * 100;
    return p === 0 ? "0%" : p < 0.1 ? "<0.1%" : p.toFixed(1) + "%";
  }
  function sameSettings(a, b) {
    if (!a || !b) return false;
    return Object.keys(KEYS).every(function (k) { return Math.abs(a[k] - b[k]) < 1e-9; });
  }
  function settingsText(s) {
    return "Riparian " + fmt(s.RIPARIAN_BUFFER_FT) + " ft · drainage " + fmt(s.DRAINAGE_BUFFER_FT) +
      " ft · canopy > " + fmt(s.TREE_CANOPY_THRESHOLD_PCT) + "% · slope > " + fmt(s.STEEP_SLOPE_THRESHOLD_PCT) + "%";
  }
  function swatch(color, alpha) {
    return "rgba(" + parseInt(color.slice(1, 3), 16) + "," + parseInt(color.slice(3, 5), 16) + "," +
      parseInt(color.slice(5, 7), 16) + "," + alpha + ")";
  }

  // ---------------------------------------------------------------- state -> view
  function isCurrent() {
    var r = st.result;
    return !!(r && !r.notCurrent && st.sel && r.selVersion === st.sel.version &&
              !st.invalid.length && sameSettings(r.settings, st.settings));
  }

  // Tell step2.js which Step 1 result is shown and whether it matches the selection and settings.
  var lastEmitted = "";
  function emitResult() {
    var r = st.result;
    var detail = {
      current: isCurrent() && !st.run,
      running: !!st.run,
      runId: r ? r.data.run_id : null,
      selVersion: r ? r.selVersion : null,
      settings: r ? r.settings : null,
      apiSettings: null
    };
    if (r) {
      detail.apiSettings = {};
      Object.keys(KEYS).forEach(function (k) { detail.apiSettings[KEYS[k]] = r.settings[k]; });
    }
    var sig = JSON.stringify(detail);
    if (sig === lastEmitted) return;
    lastEmitted = sig;
    document.dispatchEvent(new CustomEvent("place:step1-result", { detail: detail }));
  }

  function updateLegend() {
    if (!G.mapLegend) return;
    var r = st.result, items = [];
    if (r) {
      r.data.draw_order.slice().reverse().forEach(function (id) {  // top of the map first
        var ls = st.layers[id], d = r.byId[id];
        if (ls && ls.overlay && d) items.push({ label: d.name, color: d.color, alpha: d.alpha });
      });
    }
    G.mapLegend.set("step1", items, "Existing conditions");
  }

  function refresh() {
    emitResult();
    var hasSel = !!st.sel, outside = hasSel && st.sel.relation === "outside";
    var running = !!st.run, invalid = st.invalid.length > 0;
    el.btn.disabled = !hasSel || outside || invalid || running || !st.settings;
    el.btn.textContent = running ? "Running…" : "Run existing conditions";
    el.cancel.hidden = !running;
    el.progress.hidden = !running;

    var why = "";
    if (!hasSel) why = "Draw a rectangle on the Site tab first.";
    else if (outside) why = "The selection is outside the study boundary.";
    else if (invalid) why = "Fix the invalid setting" + (st.invalid.length > 1 ? "s" : "") + " first.";
    else if (!running && !st.result && st.notice === "replaced") why = "Selection changed. Run again for the new area.";
    el.why.textContent = why;
    el.why.hidden = !why;
    el.why.title = hasSel && !outside ? "" : "The run uses the part of the selection inside the study boundary.";

    el.error.hidden = !st.error;
    el.errorText.textContent = st.error ? st.error.short : "";
    el.errorDetails.hidden = !(st.error && st.error.more);
    el.errorMore.textContent = st.error && st.error.more ? st.error.more : "";

    var r = st.result;
    el.results.hidden = !r;
    if (!r) return;
    var badge, text, cls;
    if (running) {
      badge = "Recalculating"; cls = "wait";
      text = "Showing earlier results until the new run finishes.";
    } else if (r.notCurrent) {
      badge = "Not current"; cls = "stale";
      text = "Last run " + (r.notCurrent === "cancelled" ? "was cancelled" : "failed") + "; showing earlier results.";
    } else if (invalid) {
      badge = "Outdated"; cls = "stale";
      text = "A setting is invalid; showing results for the run settings.";
    } else if (!sameSettings(r.settings, st.settings)) {
      badge = "Outdated"; cls = "stale";
      text = "Settings changed since this run. Run again to update.";
    } else {
      badge = "Current"; cls = "ok";
      text = "Matches the selection and settings.";
    }
    el.badge.textContent = badge;
    el.badge.className = "s1-badge " + cls;
    el.state.textContent = text;
    el.results.classList.toggle("is-stale", cls !== "ok");
  }

  // ---------------------------------------------------------------- results
  function layerState(id) {
    if (!st.layers[id]) st.layers[id] = { on: true, opacity: 1, overlay: null };
    return st.layers[id];
  }

  function removeOverlays() {
    Object.keys(st.layers).forEach(function (id) {
      var ls = st.layers[id];
      if (ls.overlay) map.removeLayer(ls.overlay);
      ls.overlay = null;
    });
    G.updateSelectionFill();
    updateLegend();
  }

  function clearResult() {
    removeOverlays();
    st.result = null;
    el.list.innerHTML = "";
    el.opacity.innerHTML = "";
    el.meta.innerHTML = "";
    el.details.innerHTML = "";
  }

  function drawOverlay(id) {
    var r = st.result, ls = layerState(id);
    if (ls.overlay) { map.removeLayer(ls.overlay); ls.overlay = null; }
    if (!r || !ls.on) { G.updateSelectionFill(); updateLegend(); return; }
    var d = r.byId[id];
    ls.overlay = L.imageOverlay(d.image, r.data.bounds, {
      pane: "step1Pane", interactive: false, opacity: ls.opacity, className: "gis-image step1-image"
    }).addTo(map);
    // Notebook figure order: the last entry in draw_order is on top.
    ls.overlay.setZIndex(r.data.draw_order.indexOf(id) + 1);
    G.updateSelectionFill();
    updateLegend();
  }

  function setResult(data, settings, selVersion) {
    removeOverlays();
    var byId = {};
    data.layers.forEach(function (l) { byId[l.id] = l; });
    st.result = { data: data, settings: settings, selVersion: selVersion, notCurrent: null, byId: byId };
    st.notice = null;

    el.meta.innerHTML =
      "<div><dt>Area analysed</dt><dd>" + esc(G.formatAcres(data.aoi.acres)) + "</dd></div>" +
      '<div class="wide"><dt>Settings used</dt><dd>' + esc(settingsText(settings)) + "</dd></div>";

    el.list.innerHTML = "";
    el.opacity.innerHTML = "";
    LIST_ORDER.forEach(function (id) {
      var d = byId[id];
      if (!d) return;
      var ls = layerState(id);
      var row = document.createElement("div");
      row.className = "layer s1-layer" + (d.cells === 0 ? " is-none" : "");
      row.dataset.layer = id;
      row.innerHTML =
        '<label class="layer-row" title="' + esc(d.rule) + (d.cells === 0 ? ". None in this area." : "") + '">' +
        '<input type="checkbox" autocomplete="off"><i class="s1-swatch" style="background:' + swatch(d.color, d.alpha) + '"></i>' +
        '<span class="layer-name">' + esc(d.name) + '</span><span class="s1-acres">' + esc(G.formatAcres(d.acres)) +
        '<small>' + esc(pct(d.fraction)) + "</small></span></label>";
      var box = row.querySelector("input[type=checkbox]");
      box.checked = ls.on;
      box.addEventListener("change", function () {
        ls.on = box.checked;
        drawOverlay(id);
      });
      el.list.appendChild(row);

      var op = document.createElement("label");
      op.className = "opacity-row s1-opacity-row";
      op.innerHTML = '<span class="s1-op-name">' + esc(d.name) + '</span><input type="range" min="0" max="100" step="5" autocomplete="off"' +
        ' aria-label="' + esc(d.name) + ' opacity"><output></output>';
      var range = op.querySelector("input"), out = op.querySelector("output");
      range.value = String(Math.round(ls.opacity * 100));
      out.textContent = range.value + "%";
      range.addEventListener("input", function () {
        ls.opacity = Number(range.value) / 100;
        out.textContent = range.value + "%";
        if (ls.overlay) ls.overlay.setOpacity(ls.opacity);
      });
      el.opacity.appendChild(op);
    });

    var det = [];
    det.push('<div class="layer-note">Categories can overlap (for example, a tree-covered riparian buffer counts in both), ' +
      "so the acreages must not be added together. Map drawing order (top first): drainage pathways, steep slopes, " +
      "recharge zones, trees/forests, riparian areas, residual pervious.</div>");
    det.push('<div class="layer-note"><strong>How each layer is defined</strong></div>');
    LIST_ORDER.forEach(function (id) {
      if (byId[id]) det.push('<div class="layer-note">' + esc(byId[id].name) + ": " + esc(byId[id].rule) + ".</div>");
    });
    det.push('<div class="layer-note"><strong>Data limitations</strong></div>');
    (data.notes || []).forEach(function (n) { det.push('<div class="layer-note">' + esc(n) + "</div>"); });
    det.push('<div class="layer-note"><strong>Run</strong></div>');
    det.push('<div class="layer-note">Calculated on the 16.4 ft (5 m) DEM grid, EPSG:2882: ' + data.aoi.cells.toLocaleString("en-US") +
      " cells. Acreage counts whole cells whose centres are inside the selection and the study boundary, so it can differ slightly from the measured selection area.</div>");
    if (data.image_downsampled) det.push('<div class="layer-note">The map image is downsampled for display; acreage uses the full-resolution grid.</div>');
    det.push('<div class="layer-note">Run ' + esc(data.run_id) + (data.cached ? " (repeated request, served from memory)" : "") +
      ", " + fmt(data.seconds) + " s." + (data.saved_to ? " Saved to " + esc(data.saved_to) + "." : "") + "</div>");
    if (data.save_error) det.push('<div class="layer-msg">' + esc(data.save_error) + "</div>");
    el.details.innerHTML = det.join("");

    data.draw_order.forEach(drawOverlay);
  }

  // Short message (first sentence) for the panel; the full text and request details stay available.
  function errorInfo(message, status, seconds, settings) {
    var m = /^(.+?[.!?])(\s|$)/.exec(message);
    var first = m ? m[1] : message;
    var more = [message,
      (status ? "Server response " + status : "No server response") + " after " + seconds.toFixed(1) + " s.",
      "Settings sent: " + settingsText(settings) + "."].join("\n");
    return { short: "Run failed: " + first, more: more };
  }

  // The six layer definitions, from the server (names, colours and rules as used by the run).
  function loadDefs() {
    fetch("api/step1/settings", { headers: { Accept: "application/json" } })
      .catch(G.serverUnreachable)
      .then(G.readJson)
      .then(function (info) {
        // The server's limits (they can be changed by environment variable) replace the built-in ones.
        window.PLACE_CRITERIA.STEP1.forEach(function (f) {
          var s = info.settings && info.settings[KEYS[f.key]];
          if (s && typeof s.max === "number") f.max = s.max;
        });
        var limit = document.getElementById("s1-buffer-max");
        if (limit) limit.textContent = window.PLACE_CRITERIA.STEP1[0].max.toLocaleString("en-US");
        var byId = {};
        info.layers.forEach(function (l) { byId[l.id] = l; });
        el.defs.innerHTML = LIST_ORDER.filter(function (id) { return byId[id]; }).map(function (id) {
          var l = byId[id], c = l.rgba;
          return '<li><i class="s1-swatch" style="background:rgba(' + c[0] + "," + c[1] + "," + c[2] + "," + c[3] + ')"></i>' +
            '<span><span class="s1-def-name">' + esc(l.name) + '</span><span class="s1-def-rule">' + esc(l.rule) + "</span></span></li>";
        }).join("");
      })
      .catch(function (err) {
        el.defs.innerHTML = '<li class="s1-def-loading">Layer list unavailable: ' + esc(err.message) + "</li>";
      });
  }

  // ---------------------------------------------------------------- running
  function isLatest(mySeq, selVersion) {
    return mySeq === seq && !!st.sel && st.sel.version === selVersion;
  }

  function runNow() {
    if (el.btn.disabled || st.run) return;  // also blocks double clicks
    var mySeq = ++seq;
    var controller = "AbortController" in window ? new AbortController() : null;
    var settings = JSON.parse(JSON.stringify(st.settings));
    var selVersion = st.sel.version, b = st.sel.bounds;
    var token = G.newRunToken();  // identifies this run to the server (cancel names it); see backend/runs.py
    var body = { west: b.west, south: b.south, east: b.east, north: b.north, settings: {}, run_token: token };
    Object.keys(KEYS).forEach(function (k) { body.settings[KEYS[k]] = settings[k]; });
    st.run = { seq: mySeq, controller: controller, settings: settings, selVersion: selVersion, token: token };
    st.error = null;
    refresh();
    var status = null, started = Date.now();
    fetch("api/step1/run", {
      method: "POST",
      headers: G.apiHeaders(),
      body: JSON.stringify(body),
      signal: controller ? controller.signal : undefined
    })
      .catch(G.serverUnreachable)
      .then(function (res) { status = res.status; return G.readJson(res); })
      .then(function (data) {
        if (!isLatest(mySeq, selVersion)) return;  // an older run: never overwrite newer state
        if (data.run_token !== token) throw new Error("The server answered a different run.");
        var s = data.selection || {};
        if (s.west !== b.west || s.south !== b.south || s.east !== b.east || s.north !== b.north) {
          throw new Error("The server returned results for a different selection.");
        }
        var used = data.settings || {};
        Object.keys(KEYS).forEach(function (k) {
          if (typeof used[KEYS[k]] !== "number" || Math.abs(used[KEYS[k]] - settings[k]) > 1e-9) {
            throw new Error("The server used different settings from the ones shown (" + KEYS[k] + ").");
          }
        });
        st.run = null;
        setResult(data, settings, selVersion);
        refresh();
      })
      .catch(function (err) {
        if (!isLatest(mySeq, selVersion) || (err && err.name === "AbortError")) return;
        st.run = null;
        st.error = errorInfo(err && err.message ? err.message : String(err), status, (Date.now() - started) / 1000, settings);
        if (st.result) st.result.notCurrent = "failed";
        refresh();
      });
  }

  // Stop the current run (if any). Its response, should it still arrive, is ignored.
  function stopRun(reason) {
    if (!st.run) return;
    seq += 1;
    var token = st.run.token;
    if (st.run.controller) st.run.controller.abort();
    st.run = null;
    // Cancels only this page's run with this token (other sessions and this page's newer runs are unaffected).
    fetch("api/step1/cancel", { method: "POST", headers: G.apiHeaders(), body: JSON.stringify({ run_token: token }),
                                keepalive: true }).catch(function () {});
    if (reason === "cancelled" && st.result) st.result.notCurrent = "cancelled";
  }

  el.btn.addEventListener("click", runNow);
  el.cancel.addEventListener("click", function () { stopRun("cancelled"); refresh(); });
  el.reset.addEventListener("click", function () { document.dispatchEvent(new CustomEvent("place:step1-reset")); });

  // ---------------------------------------------------------------- events
  document.addEventListener("place:config-rendered", function () {
    var slot = document.getElementById("step1-run-slot");
    if (slot && node.parentNode !== slot) slot.appendChild(node);
  });

  document.addEventListener("place:step1-settings", function (e) {
    st.settings = e.detail.values;
    st.invalid = e.detail.invalid || [];
    refresh();
  });

  document.addEventListener("place:selection", function (e) {
    var d = e.detail;
    if (d.kind === "area") {
      if (st.sel && st.sel.version === d.version) st.sel.relation = d.relation;
      refresh();
      return;
    }
    var had = !!(st.result || st.run);
    stopRun("selection");
    clearResult();
    st.error = null;
    if (d.kind === "cleared") {
      st.sel = null;
      st.notice = null;
    } else {
      st.sel = { version: d.version, bounds: d.bounds, relation: null };
      st.notice = had ? "replaced" : null;
    }
    refresh();
  });

  G.setExtraOverlayCheck(function () {
    return Object.keys(st.layers).some(function (id) { return !!st.layers[id].overlay; });
  });

  loadDefs();
  refresh();

  // Read-only handle for testing and debugging.
  window.giPlaceStep1 = {
    state: function () {
      var r = st.result;
      return {
        selection: st.sel, running: !!st.run, error: st.error && st.error.short, errorDetails: st.error && st.error.more, notice: st.notice, current: isCurrent(),
        badge: el.results.hidden ? null : el.badge.textContent, buttonDisabled: el.btn.disabled,
        why: el.why.textContent,
        result: r && { runId: r.data.run_id, selVersion: r.selVersion, settings: r.settings, notCurrent: r.notCurrent,
                       acres: r.data.layers.reduce(function (o, l) { o[l.id] = l.acres; return o; }, {}) },
        overlays: Object.keys(st.layers).filter(function (id) { return st.layers[id].overlay && map.hasLayer(st.layers[id].overlay); }),
        opacity: Object.keys(st.layers).reduce(function (o, id) { o[id] = st.layers[id].opacity; return o; }, {})
      };
    }
  };
})();
