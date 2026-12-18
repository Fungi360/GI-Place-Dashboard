/* GI PLACE Step 2: "Run feasibility" for the selected area and runoff-source/BMP combination
 * (backend/step2.py; all 16 combinations of the Step 2 notebook).
 *
 * Inputs: the selected BMP and its own feasibility values from bmp-config.js ("place:step2-settings"), the
 * committed selection from app.js ("place:selection") and the Step 1 result from step1.js
 * ("place:step1-result"). BMPs that use residual pervious or riparian areas need a *current* Step 1 result
 * for the same selection and Step 1 settings (the server checks the Step 1 run id again); at-source BMPs
 * (green roof, rainwater harvesting, pervious pavement) do not use Step 1 at all. Each result remembers its
 * selection version, BMP, values and (if used) Step 1 run:
 *   - a different BMP, changed values or, where used, a changed Step 1 result mark it outdated (kept, labelled);
 *   - a replaced selection removes it; clearing removes it;
 *   - a failed or cancelled rerun never relabels earlier results as current;
 *   - only the newest request may update the panel (sequence number + selection version + abort).
 * The result summary shows the settings the server reports it used (verified against those sent).
 */
(function () {
  "use strict";

  var G = window.giPlace;
  if (!G) return;
  var map = G.map;

  // Interface parameter -> API setting, with the short label and unit used in summaries (display order).
  var PARAMS = {
    dist_min: { api: "dist_min_ft", label: "Distance", unit: "ft" },
    dist_max: { api: "dist_max_ft", label: "Distance", unit: "ft" },
    slope_max: { api: "slope_max_pct", label: "Slope", unit: "%" },
    gw_min: { api: "gw_min_ft", label: "Groundwater depth", unit: "ft" },
    rip_min: { api: "rip_min_ft", label: "Riparian setback", unit: "ft" }
  };
  var API_TO_PARAM = {};
  Object.keys(PARAMS).forEach(function (k) { API_TO_PARAM[PARAMS[k].api] = k; });
  var OPS = { dist_min: ">", dist_max: "<", slope_max: "<", gw_min: "≥", rip_min: "≥" };

  var st = {
    sel: null,        // { version, bounds, relation }
    cfg: null,        // { bmpId, bmpName, sourceName, runnable, step1, atSource, params, values, defaults, ops, invalid }
    s1: null,         // { current, running, runId, selVersion, settings, apiSettings }
    run: null,        // { seq, controller }
    result: null,     // { data, values, bmpId, label, usesStep1, step1RunId, selVersion, notCurrent }
    error: null,      // { short, more }
    notice: null,     // "replaced" after the selection changed
    layer: { on: true, opacity: 1, overlay: null }
  };
  var seq = 0;

  // ---------------------------------------------------------------- DOM
  var node = document.createElement("div");
  node.className = "step1-run step2-run";
  node.innerHTML =
    '<div class="step1-actions">' +
    '  <button type="button" class="btn primary" id="step2-run-btn">Run feasibility</button>' +
    '  <button type="button" class="btn small" id="step2-cancel" hidden>Cancel</button>' +
    "</div>" +
    '<p class="hint" id="step2-why"></p>' +
    '<div class="inline-status" id="step2-progress" hidden><span class="spinner" aria-hidden="true"></span>' +
    "<span>Finding feasible locations…</span></div>" +
    '<div class="inline-error s1-error" id="step2-error" role="alert" hidden><span id="step2-error-text"></span>' +
    '  <details class="s1-error-details" id="step2-error-details" hidden><summary>Error details</summary><div id="step2-error-more"></div></details></div>' +
    '<section class="step1-results" id="step2-results" aria-labelledby="step2-results-heading" hidden>' +
    '  <div class="step1-head"><h3 id="step2-results-heading">Feasibility results</h3><span class="s1-badge" id="step2-badge"></span></div>' +
    '  <p class="step1-state" id="step2-state" aria-live="polite"></p>' +
    '  <dl class="facts step1-meta" id="step2-meta"></dl>' +
    '  <div class="layer-list" id="step2-list"></div>' +
    '  <p class="step2-empty" id="step2-empty" hidden></p>' +
    '  <details class="layer-details s1-opacity" id="step2-opacity"><summary>Layer opacity</summary><div id="step2-opacity-body"></div></details>' +
    '  <details class="layer-details" id="step2-details"><summary>Details and data limitations</summary><div id="step2-details-body"></div></details>' +
    "</section>";
  var el = {
    btn: node.querySelector("#step2-run-btn"), cancel: node.querySelector("#step2-cancel"),
    why: node.querySelector("#step2-why"), progress: node.querySelector("#step2-progress"),
    error: node.querySelector("#step2-error"), errorText: node.querySelector("#step2-error-text"),
    errorDetails: node.querySelector("#step2-error-details"), errorMore: node.querySelector("#step2-error-more"),
    results: node.querySelector("#step2-results"), badge: node.querySelector("#step2-badge"),
    state: node.querySelector("#step2-state"), meta: node.querySelector("#step2-meta"),
    list: node.querySelector("#step2-list"), empty: node.querySelector("#step2-empty"),
    opacity: node.querySelector("#step2-opacity-body"), details: node.querySelector("#step2-details-body")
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
  function sameValues(a, b) {
    if (!a || !b) return false;
    var ka = Object.keys(a).sort(), kb = Object.keys(b).sort();
    if (ka.join() !== kb.join()) return false;
    return ka.every(function (k) { return Math.abs(a[k] - b[k]) < 1e-9; });
  }
  function usesStep1(cfg) { return !!(cfg && cfg.step1 && cfg.step1.length); }

  // One item per setting, in a fixed order, e.g. "Distance > 10 and < 60 ft (max edited; default 50)",
  // "Slope < 5 %". Edited values are those that differ from the BMP's notebook default.
  function settingItems(values, defaults) {
    function edited(k) { return defaults && defaults[k] != null && Math.abs(defaults[k] - values[k]) > 1e-9; }
    var items = [];
    if (values.dist_min != null && values.dist_max != null) {
      var notes = ["dist_min", "dist_max"].filter(edited).map(function (k) {
        return (k === "dist_min" ? "min" : "max") + " edited; default " + fmt(defaults[k]);
      });
      items.push("Distance > " + fmt(values.dist_min) + " and < " + fmt(values.dist_max) + " ft" +
        (notes.length ? " (" + notes.join("; ") + ")" : ""));
    }
    Object.keys(PARAMS).forEach(function (k) {
      if (values[k] == null) return;
      if ((k === "dist_min" || k === "dist_max") && values.dist_min != null && values.dist_max != null) return;
      var p = PARAMS[k], t = p.label + " " + OPS[k] + " " + fmt(values[k]) + " " + p.unit;
      if (edited(k)) t += " (edited; default " + fmt(defaults[k]) + ")";
      items.push(t);
    });
    return items;
  }
  function settingsText(values, defaults) {
    var items = settingItems(values, defaults);
    return items.length ? items.join(" · ") : "At the source; no thresholds";
  }
  function s1Text(s) {
    return "riparian " + fmt(s.RIPARIAN_BUFFER_FT) + " ft, drainage " + fmt(s.DRAINAGE_BUFFER_FT) + " ft, canopy > " +
      fmt(s.TREE_CANOPY_THRESHOLD_PCT) + "%, steep slope > " + fmt(s.STEEP_SLOPE_THRESHOLD_PCT) + "%";
  }
  function swatch(color, alpha) {
    return "rgba(" + parseInt(color.slice(1, 3), 16) + "," + parseInt(color.slice(3, 5), 16) + "," +
      parseInt(color.slice(5, 7), 16) + "," + alpha + ")";
  }
  // Server settings ({dist_min_ft: ...}) -> interface values ({dist_min: ...}).
  function fromApi(obj) {
    var out = {};
    Object.keys(obj || {}).forEach(function (k) { if (API_TO_PARAM[k]) out[API_TO_PARAM[k]] = obj[k]; });
    return out;
  }

  // ---------------------------------------------------------------- state -> view
  function step1Ready() {
    return !!(st.s1 && st.s1.current && st.sel && st.s1.selVersion === st.sel.version);
  }

  // Why the result is not current, or null when it is.
  function staleReason() {
    var r = st.result, c = st.cfg;
    if (!r) return null;
    if (r.notCurrent) return "Last run " + (r.notCurrent === "cancelled" ? "was cancelled" : "failed") + "; showing earlier results.";
    if (!c || c.bmpId !== r.bmpId) return "Shown for " + r.label + ". Run again for the selected BMP.";
    if (c.invalid.length) return "A setting is invalid; showing results for the run settings.";
    if (!sameValues(r.values, c.values)) return "Settings changed since this run. Run again to update.";
    if (r.usesStep1 && (!st.s1 || !st.s1.current || st.s1.runId !== r.step1RunId)) {
      return "Existing conditions changed since this run. Run existing conditions, then feasibility, again.";
    }
    return null;
  }

  function isCurrent() {
    return !!(st.result && !st.run && st.sel && st.result.selVersion === st.sel.version && staleReason() === null);
  }

  function refresh() {
    var hasSel = !!st.sel, outside = hasSel && st.sel.relation === "outside";
    var running = !!st.run, c = st.cfg;
    var invalid = !!(c && c.invalid.length), runnable = !!(c && c.runnable), needs = usesStep1(c);
    el.btn.disabled = !hasSel || outside || !c || !runnable || invalid || running || (needs && !step1Ready());
    el.btn.textContent = running ? "Running…" : "Run feasibility";
    el.cancel.hidden = !running;
    el.progress.hidden = !running;

    var why = "";
    if (!hasSel) why = "Draw a rectangle on the Site tab first.";
    else if (outside) why = "The selection is outside the study boundary.";
    else if (c && !runnable) why = "Not implemented yet for " + c.bmpName.toLowerCase() + " (" + c.sourceName.toLowerCase() + ").";
    else if (invalid) why = "Fix the invalid setting" + (c.invalid.length > 1 ? "s" : "") + " first.";
    else if (needs && st.s1 && st.s1.running) why = "Waiting for existing conditions to finish.";
    else if (needs && (!st.s1 || !st.s1.runId || st.s1.selVersion !== st.sel.version)) why = "Run existing conditions for this selection first (above).";
    else if (needs && !st.s1.current) why = "Existing-condition settings changed. Run existing conditions again first.";
    else if (!running && !st.result && st.notice === "replaced") why = "Selection changed. Run again for the new area.";
    el.why.textContent = why;
    el.why.hidden = !why;

    el.error.hidden = !st.error;
    el.errorText.textContent = st.error ? st.error.short : "";
    el.errorDetails.hidden = !(st.error && st.error.more);
    el.errorMore.textContent = st.error && st.error.more ? st.error.more : "";

    var r = st.result;
    el.results.hidden = !r;
    if (!r) return;
    var badge, text, cls, reason = staleReason();
    if (running) {
      badge = "Recalculating"; cls = "wait";
      text = "Showing earlier results until the new run finishes.";
    } else if (reason) {
      badge = r.notCurrent ? "Not current" : "Outdated"; cls = "stale";
      text = reason;
    } else {
      badge = "Current"; cls = "ok";
      text = r.usesStep1 ? "Matches the selection, existing conditions and settings." : "Matches the selection and BMP.";
    }
    el.badge.textContent = badge;
    el.badge.className = "s1-badge " + cls;
    el.state.textContent = text;
    el.results.classList.toggle("is-stale", cls !== "ok");
  }

  // ---------------------------------------------------------------- results
  function updateLegend() {
    if (!G.mapLegend) return;
    var r = st.result, items = [];
    if (r && st.layer.overlay) items.push({ label: "Feasible: " + r.label, color: r.data.feasible.color, alpha: r.data.feasible.alpha });
    G.mapLegend.set("step2", items, "Feasibility");
  }

  function removeOverlay() {
    if (st.layer.overlay) map.removeLayer(st.layer.overlay);
    st.layer.overlay = null;
    G.updateSelectionFill();
    updateLegend();
  }

  function clearResult() {
    removeOverlay();
    st.result = null;
    el.list.innerHTML = "";
    el.opacity.innerHTML = "";
    el.meta.innerHTML = "";
    el.details.innerHTML = "";
    el.empty.hidden = true;
  }

  function drawOverlay() {
    var r = st.result, ls = st.layer;
    if (ls.overlay) { map.removeLayer(ls.overlay); ls.overlay = null; }
    if (r && ls.on && r.data.feasible.cells > 0) {
      ls.overlay = L.imageOverlay(r.data.feasible.image, r.data.bounds, {
        pane: "step2Pane", interactive: false, opacity: ls.opacity, className: "gis-image step2-image"
      }).addTo(map);
    }
    G.updateSelectionFill();
    updateLegend();
  }

  function setResult(data, values, cfg, s1, selVersion) {
    removeOverlay();
    var needs = !!data.step1;
    var label = data.bmp.name.replace(/\s*\(.*\)$/, "").toLowerCase() + ", " + data.bmp.source_name.toLowerCase();
    st.result = { data: data, values: values, bmpId: cfg.bmpId, label: label, usesStep1: needs,
                  step1RunId: needs ? data.step1.run_id : null, selVersion: selVersion, notCurrent: null };
    st.notice = null;
    var f = data.feasible;
    // The summary shows what the server reports it used (checked against what was sent in runNow).
    var used = fromApi(data.settings), defs = fromApi(data.defaults);
    var s1Line = !needs ? "Not used (at source)"
      : data.step1.layers.indexOf("riparian") >= 0 ? "Pervious and riparian areas" : "Pervious areas";

    el.meta.innerHTML =
      "<div><dt>BMP</dt><dd>" + esc(data.bmp.name + " · " + data.bmp.source_name) + "</dd></div>" +
      "<div><dt>Area analysed</dt><dd>" + esc(G.formatAcres(data.aoi.acres)) + "</dd></div>" +
      '<div class="wide"><dt>Settings used</dt><dd>' + esc(settingsText(used, defs)) + "</dd></div>" +
      '<div class="wide"><dt>Existing conditions</dt><dd>' + esc(s1Line) + "</dd></div>";

    var row = document.createElement("div");
    row.className = "layer s1-layer" + (f.cells === 0 ? " is-none" : "");
    row.innerHTML =
      '<label class="layer-row" title="Cells that pass every feasibility rule' + (f.cells === 0 ? ". None in this area." : "") + '">' +
      '<input type="checkbox" autocomplete="off"' + (f.cells === 0 ? " disabled" : "") + '><i class="s1-swatch" style="background:' + swatch(f.color, f.alpha) + '"></i>' +
      '<span class="layer-name">' + esc(f.name) + '</span><span class="s1-acres">' + esc(G.formatAcres(f.acres)) +
      "<small>" + esc(pct(f.fraction)) + "</small></span></label>";
    var box = row.querySelector("input");
    box.checked = st.layer.on;
    box.addEventListener("change", function () { st.layer.on = box.checked; drawOverlay(); });
    el.list.innerHTML = "";
    el.list.appendChild(row);

    el.empty.hidden = f.cells !== 0;
    el.empty.textContent = f.cells === 0 ? "No feasible locations in this area with these settings. " +
      "Details shows which rule removed the remaining cells." : "";

    el.opacity.innerHTML = "";
    var op = document.createElement("label");
    op.className = "opacity-row s1-opacity-row";
    op.innerHTML = '<span class="s1-op-name">' + esc(f.name) + '</span><input type="range" min="0" max="100" step="5" autocomplete="off"' +
      ' aria-label="Feasible locations opacity"><output></output>';
    var range = op.querySelector("input"), out = op.querySelector("output");
    range.value = String(Math.round(st.layer.opacity * 100));
    out.textContent = range.value + "%";
    range.addEventListener("input", function () {
      st.layer.opacity = Number(range.value) / 100;
      out.textContent = range.value + "%";
      if (st.layer.overlay) st.layer.overlay.setOpacity(st.layer.opacity);
    });
    el.opacity.appendChild(op);

    var det = [];
    det.push('<div class="layer-note"><strong>Rule breakdown</strong> (area left after each rule; notebook function ' +
      esc(data.bmp.notebook_rule) + ")</div>");
    det.push('<table class="s2-breakdown"><tbody>' + data.breakdown.map(function (b) {
      return "<tr><td>" + esc(b.label) + '</td><td class="num">' + esc(G.formatAcres(b.acres)) + "</td></tr>";
    }).join("") + "</tbody></table>");
    if (data.breakdown.length > 1) {
      det.push('<div class="layer-note">The last line is the feasible area. A cell must also have data for every input the rule checks.</div>');
    }
    det.push('<div class="layer-note"><strong>Existing conditions used</strong></div>');
    det.push(needs
      ? '<div class="layer-note">Run ' + esc(data.step1.run_id) + " (" + esc(s1Text(s1.settings)) + "), same selection." +
        (data.step1.reused_from_memory ? "" : " Recalculated on the server with the same settings.") + "</div>"
      : '<div class="layer-note">None: this BMP is placed at the runoff source and does not use existing conditions.</div>');
    det.push('<div class="layer-note"><strong>Data limitations</strong></div>');
    (data.notes || []).forEach(function (n) { det.push('<div class="layer-note">' + esc(n) + "</div>"); });
    det.push('<div class="layer-note"><strong>Run</strong></div>');
    det.push('<div class="layer-note">Calculated on the 16.4 ft (5 m) DEM grid, EPSG:2882: ' + data.aoi.cells.toLocaleString("en-US") +
      " cells, " + f.cells.toLocaleString("en-US") + " feasible. Acreage counts whole cells whose centres are inside the selection and the study boundary.</div>");
    if (data.image_downsampled) det.push('<div class="layer-note">The map image is downsampled for display; acreage uses the full-resolution grid.</div>');
    det.push('<div class="layer-note">Run ' + esc(data.run_id) + (data.cached ? " (repeated request, served from memory)" : "") +
      ", " + fmt(data.seconds) + " s." + (data.saved_to ? " Saved to " + esc(data.saved_to) + "." : "") + "</div>");
    if (data.save_error) det.push('<div class="layer-msg">' + esc(data.save_error) + "</div>");
    el.details.innerHTML = det.join("");

    drawOverlay();
  }

  function errorInfo(message, status, seconds, values, defaults, s1) {
    var m = /^(.+?[.!?])(\s|$)/.exec(message);
    var first = m ? m[1] : message;
    var lines = [message,
      (status ? "Server response " + status : "No server response") + " after " + seconds.toFixed(1) + " s.",
      "Settings sent: " + settingsText(values, defaults) + "."];
    if (s1) lines.push("Existing conditions: run " + s1.runId + " (" + s1Text(s1.settings) + ").");
    return { short: "Run failed: " + first, more: lines.join("\n") };
  }

  // ---------------------------------------------------------------- running
  function isLatest(mySeq, selVersion) {
    return mySeq === seq && !!st.sel && st.sel.version === selVersion;
  }

  function runNow() {
    if (el.btn.disabled || st.run) return;  // also blocks double clicks
    var mySeq = ++seq;
    var controller = "AbortController" in window ? new AbortController() : null;
    var cfg = JSON.parse(JSON.stringify(st.cfg)), needs = usesStep1(cfg);
    var s1 = needs ? JSON.parse(JSON.stringify(st.s1)) : null;
    var values = cfg.values, selVersion = st.sel.version, b = st.sel.bounds;
    var token = G.newRunToken();  // identifies this run to the server (cancel names it); see backend/runs.py
    var body = { west: b.west, south: b.south, east: b.east, north: b.north, bmp: cfg.bmpId, settings: {},
                 run_token: token };
    Object.keys(values).forEach(function (k) { body.settings[PARAMS[k].api] = values[k]; });  // this BMP's settings only
    if (needs) body.step1 = { run_id: s1.runId, settings: s1.apiSettings };
    st.run = { seq: mySeq, controller: controller, token: token };
    st.error = null;
    refresh();
    var status = null, started = Date.now();
    fetch("api/step2/run", {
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
        if (!data.bmp || data.bmp.id !== cfg.bmpId) throw new Error("The server returned results for a different BMP.");
        if (needs && (!data.step1 || data.step1.run_id !== s1.runId)) throw new Error("The server used a different existing-conditions run.");
        if (!needs && data.step1) throw new Error("The server used existing conditions for an at-source BMP.");
        var used = data.settings || {};
        if (Object.keys(used).length !== Object.keys(values).length) throw new Error("The server used a different set of settings.");
        Object.keys(values).forEach(function (k) {
          var u = used[PARAMS[k].api];
          if (typeof u !== "number" || Math.abs(u - values[k]) > 1e-9) {
            throw new Error("The server used different settings from the ones shown (" + PARAMS[k].api + ").");
          }
        });
        st.run = null;
        setResult(data, values, cfg, s1, selVersion);
        refresh();
      })
      .catch(function (err) {
        if (!isLatest(mySeq, selVersion) || (err && err.name === "AbortError")) return;
        st.run = null;
        st.error = errorInfo(err && err.message ? err.message : String(err), status, (Date.now() - started) / 1000,
                             values, cfg.defaults, s1);
        if (st.result) st.result.notCurrent = "failed";
        refresh();
      });
  }

  function stopRun(reason) {
    if (!st.run) return;
    seq += 1;
    var token = st.run.token;
    if (st.run.controller) st.run.controller.abort();
    st.run = null;
    // Cancels only this page's run with this token (other sessions and this page's newer runs are unaffected).
    fetch("api/step2/cancel", { method: "POST", headers: G.apiHeaders(), body: JSON.stringify({ run_token: token }),
                                keepalive: true }).catch(function () {});
    if (reason === "cancelled" && st.result) st.result.notCurrent = "cancelled";
  }

  el.btn.addEventListener("click", runNow);
  el.cancel.addEventListener("click", function () { stopRun("cancelled"); refresh(); });

  // ---------------------------------------------------------------- events
  document.addEventListener("place:config-rendered", function () {
    var slot = document.getElementById("step2-run-slot");
    if (slot && node.parentNode !== slot) slot.appendChild(node);
  });

  document.addEventListener("place:step2-settings", function (e) {
    st.cfg = e.detail;
    refresh();
  });

  document.addEventListener("place:step1-result", function (e) {
    st.s1 = e.detail;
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

  G.setExtraOverlayCheck(function () { return !!st.layer.overlay; });

  refresh();

  // Read-only handle for testing and debugging.
  window.giPlaceStep2 = {
    state: function () {
      var r = st.result;
      return {
        selection: st.sel, running: !!st.run, error: st.error && st.error.short, errorDetails: st.error && st.error.more,
        notice: st.notice, current: isCurrent(), badge: el.results.hidden ? null : el.badge.textContent,
        stateText: el.results.hidden ? null : el.state.textContent,
        buttonDisabled: el.btn.disabled, why: el.why.textContent, bmp: st.cfg && st.cfg.bmpId,
        cfgValues: st.cfg && st.cfg.values,
        step1: st.s1 && { current: st.s1.current, runId: st.s1.runId },
        result: r && { runId: r.data.run_id, bmpId: r.bmpId, values: r.values, serverSettings: r.data.settings,
                       usesStep1: r.usesStep1, step1RunId: r.step1RunId, notCurrent: r.notCurrent,
                       acres: r.data.feasible.acres, cells: r.data.feasible.cells,
                       summary: el.meta.textContent, breakdown: r.data.breakdown.map(function (b) { return b.id; }) },
        overlay: !!(st.layer.overlay && map.hasLayer(st.layer.overlay)), opacity: st.layer.opacity
      };
    }
  };
})();
