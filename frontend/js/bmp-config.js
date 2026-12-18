/* GI PLACE Stage D: BMP configuration interface. Step 1 (existing conditions) settings are run by
 * step1.js through the "place:step1-settings" event; the selected BMP's Step 2 settings by step2.js through
 * "place:step2-settings" (all 16 combinations). Step 3 (prioritization, incl. storm event and storage) is
 * configuration only and shown disabled ("Not implemented yet").
 * Uses the documented values in bmp-criteria.js. Edits are kept in memory for the session:
 * each source/BMP combination keeps its own Step 2 thresholds and storage value, while Step 1
 * and Step 3 settings are shared, as in the PLACE notebooks.
 */
(function () {
  "use strict";

  var C = window.PLACE_CRITERIA;
  var root = document.getElementById("bmp-config");
  if (!C || !root) return;

  var BY_ID = {};
  C.BMPS.forEach(function (b) { BY_ID[b.id] = b; });
  var CRIT_KEYS = C.CRITERIA.map(function (c) { return c.key; });
  var RI5 = 1.12;  // Saaty random index for n = 5, as in the Step 3 notebook
  var MAX_DISTANCE_FT = 1000;  // processing limit of this prototype (backend/step2.py MAX_DISTANCE_FT)

  // ---------------------------------------------------------------- state
  var state = null;

  function freshBmp(b) {
    var v = { screens: {} };
    b.screens.forEach(function (s) { v.screens[s.param] = s.def; });
    if (b.cistern) v.cisternL = C.CISTERN_LITERS;
    else v.depthCm = C.DEPTH_CM[b.depthType];
    return v;
  }

  function freshStep3() {
    var limits = {};
    C.CRITERIA.forEach(function (c) { limits[c.key] = c.def.slice(); });
    return { limits: limits, ahp: JSON.parse(JSON.stringify(C.AHP_DEFAULT)) };
  }

  function freshStep1() {
    var s = {};
    C.STEP1.forEach(function (f) { s[f.key] = f.def; });
    return s;
  }

  function resetAll() {
    state = {
      source: "roof",
      bmpBySource: { roof: "03_roof_bioretention_rain_garden", parking: "06_parking_infiltration_trench", site: "11_site_bioswale" },
      storm: "2yr_24hr",
      bmp: {},             // id -> edited values (created on first visit)
      step1: freshStep1(),
      step3: freshStep3(),
      invalid: {}          // field id -> message, for entries not applied
    };
  }

  function currentBmp() { return BY_ID[state.bmpBySource[state.source]]; }
  function bmpVals(b) {
    if (!state.bmp[b.id]) state.bmp[b.id] = freshBmp(b);
    return state.bmp[b.id];
  }

  // ---------------------------------------------------------------- helpers
  function esc(v) {
    return String(v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fmt(v, maxDigits) {
    return Number(v).toLocaleString("en-US", { maximumFractionDigits: maxDigits == null ? 2 : maxDigits });
  }
  function parseNumber(raw) {
    var t = String(raw).trim();
    if (!t) return NaN;
    var m = /^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/.exec(t);  // allow "1/3" for AHP judgments
    if (m) return Number(m[1]) / Number(m[2]);
    return /^-?\d*\.?\d+(e-?\d+)?$/i.test(t) ? Number(t) : NaN;
  }
  function same(a, b) { return Math.abs(a - b) < 1e-9; }
  function sourceName(id) { return C.SOURCES.filter(function (s) { return s.id === id; })[0].name; }

  // ---------------------------------------------------------------- AHP
  function ahpMatrix() {
    var n = CRIT_KEYS.length, m = [];
    for (var i = 0; i < n; i++) {
      m.push([]);
      for (var j = 0; j < n; j++) {
        if (i === j) m[i][j] = 1;
        else if (i < j) m[i][j] = state.step3.ahp[CRIT_KEYS[i] + "|" + CRIT_KEYS[j]];
        else m[i][j] = 1 / state.step3.ahp[CRIT_KEYS[j] + "|" + CRIT_KEYS[i]];
      }
    }
    return m;
  }

  // Principal eigenvector by power iteration, as in the Step 3 notebook's compute_ahp_weights_and_cr.
  function ahpWeights() {
    var m = ahpMatrix(), n = m.length, v = [];
    for (var i = 0; i < n; i++) v.push(1 / n);
    for (var k = 0; k < 500; k++) {
      var nv = m.map(function (row) { return row.reduce(function (s, x, j) { return s + x * v[j]; }, 0); });
      var tot = nv.reduce(function (a, b) { return a + b; }, 0);
      nv = nv.map(function (x) { return x / tot; });
      var diff = Math.max.apply(null, nv.map(function (x, j) { return Math.abs(x - v[j]); }));
      v = nv;
      if (diff < 1e-14) break;
    }
    var av = m.map(function (row) { return row.reduce(function (s, x, j) { return s + x * v[j]; }, 0); });
    var lambda = av.reduce(function (s, x, j) { return s + x / v[j]; }, 0) / n;
    var ci = Math.max(0, (lambda - n) / (n - 1));
    var w = {};
    CRIT_KEYS.forEach(function (key, idx) { w[key] = v[idx]; });
    return { weights: w, lambda: lambda, ci: ci, cr: ci / RI5 };
  }

  // Weights applied to the selected BMP (green roof drops Ksat and renormalises, per Step 3).
  function bmpWeights(b, base) {
    var ex = b.excludes || [], tot = 0, out = {};
    CRIT_KEYS.forEach(function (k) { if (ex.indexOf(k) < 0) tot += base[k]; });
    CRIT_KEYS.forEach(function (k) { out[k] = ex.indexOf(k) < 0 ? base[k] / tot : null; });
    return out;
  }

  // ---------------------------------------------------------------- validation
  function setInvalid(fieldId, message) {
    if (message) state.invalid[fieldId] = message;
    else delete state.invalid[fieldId];
    var input = root.querySelector('[data-field="' + fieldId + '"]');
    var msg = root.querySelector('[data-error-for="' + fieldId + '"]');
    if (input) {
      input.classList.toggle("invalid", !!message);
      input.setAttribute("aria-invalid", message ? "true" : "false");
    }
    if (msg) { msg.textContent = message || ""; msg.hidden = !message; }
    if (root.querySelector("#cfg-summary")) renderSummary();
  }

  function validateScreen(b, param, value) {
    if (!isFinite(value)) return "Enter a number.";
    if (value < 0) return "Must be 0 or more.";
    var v = bmpVals(b).screens;
    if (param === "dist_min" && v.dist_max != null && value >= v.dist_max) return "Minimum must be less than the maximum (" + fmt(v.dist_max) + " ft).";
    if (param === "dist_max" && v.dist_min != null && value <= v.dist_min) return "Maximum must be greater than the minimum (" + fmt(v.dist_min) + " ft).";
    if ((param === "dist_max" || param === "dist_min" || param === "rip_min") && value > MAX_DISTANCE_FT) {
      return "Up to " + fmt(MAX_DISTANCE_FT) + " ft (prototype processing limit).";
    }
    return null;
  }

  function validateBreak(c, idx, value) {
    if (!isFinite(value)) return "Enter a number.";
    if (value < 0) return "Must be 0 or more.";
    var other = state.step3.limits[c.key][1 - idx];
    if (idx === 0 && value >= other) return "Break 1 must be less than Break 2 (" + fmt(other) + ").";
    if (idx === 1 && value <= other) return "Break 2 must be greater than Break 1 (" + fmt(other) + ").";
    if (c.maxPct && value > 100) return "A percentage cannot exceed 100.";
    return null;
  }

  // ---------------------------------------------------------------- rendering
  function render() {
    var b = currentBmp();
    root.innerHTML =
      '<details class="cfg-section step1-section" open data-section="step1"><summary>Existing conditions <span class="scope">All BMPs</span></summary>' +
      '<div class="cfg-body" id="cfg-step1"></div><div id="step1-run-slot"></div></details>' +
      selectorsHtml(b) +
      '<details class="cfg-section" open data-section="step2"><summary>Feasibility <span class="scope">This BMP</span></summary>' +
      '<div class="cfg-body" id="cfg-step2"></div><div id="step2-run-slot"></div></details>' +
      '<details class="cfg-section" data-section="step3"><summary>Prioritization <span class="scope not-impl">Not implemented yet</span></summary><div class="cfg-body" id="cfg-step3"></div></details>' +
      '<details class="cfg-section" data-section="summary"><summary>Configuration summary</summary><div class="cfg-summary" id="cfg-summary" aria-live="polite"></div></details>' +
      '<details class="cfg-section" data-section="notes"><summary>Reference notes</summary><div class="cfg-body"><ul class="ref-notes">' +
      C.REFERENCE_NOTES.map(function (n) { return "<li>" + esc(n) + "</li>"; }).join("") + "</ul>" +
      '<div class="crit-name">Analysis variable names</div><ul class="ref-notes" id="cfg-varnames"></ul></div></details>' +
      '<div class="cfg-actions"><button type="button" class="btn" id="cfg-reset-all">Reset all to defaults</button></div>';
    wireSelectors();
    renderStep2();
    renderStep3();
    renderStep1();
    renderSummary();
    document.dispatchEvent(new CustomEvent("place:config-rendered"));
    emitStep1();
    root.querySelector("#cfg-reset-all").addEventListener("click", function () {
      var open = openSections();
      resetAll();
      render();
      restoreSections(open);
      flash("All settings restored to the documented defaults.");
    });
  }

  function openSections() {
    var o = {};
    root.querySelectorAll("details.cfg-section").forEach(function (d) { o[d.dataset.section] = d.open; });
    return o;
  }
  function restoreSections(o) {
    root.querySelectorAll("details.cfg-section").forEach(function (d) { if (d.dataset.section in o) d.open = o[d.dataset.section]; });
  }

  function selectorsHtml(b) {
    var srcOpts = C.SOURCES.map(function (s) {
      return '<option value="' + s.id + '"' + (s.id === state.source ? " selected" : "") + ">" + esc(s.name) + "</option>";
    }).join("");
    function opt(x) {
      return '<option value="' + x.id + '"' + (x.id === b.id ? " selected" : "") + ">" + esc(x.name) + "</option>";
    }
    var forSource = C.BMPS.filter(function (x) { return x.source === state.source; });
    var configOnly = forSource.filter(function (x) { return !x.runnable; });
    // All 16 combinations run; the grouping only appears if a BMP is ever marked not runnable.
    var bmpOpts = !configOnly.length ? forSource.map(opt).join("")
      : '<optgroup label="Feasibility run available">' + forSource.filter(function (x) { return x.runnable; }).map(opt).join("") +
        '</optgroup><optgroup label="Settings only (not implemented yet)">' + configOnly.map(opt).join("") + "</optgroup>";
    return '<div class="cfg-grid cfg-box">' +
      '<label for="cfg-source">Runoff source</label><select id="cfg-source" autocomplete="off">' + srcOpts + "</select>" +
      '<label for="cfg-bmp">BMP type</label><select id="cfg-bmp" autocomplete="off">' + bmpOpts + "</select>" +
      "</div>";
  }

  // Storm event: used by prioritization (Step 3) only; shown in that (disabled) section.
  function stormHtml() {
    var stormOpts = C.STORMS.map(function (s) {
      return '<option value="' + s.id + '"' + (s.id === state.storm ? " selected" : "") + (s.available ? "" : " disabled") + ">" +
        esc(s.name) + (s.available ? "" : " (no data)") + "</option>";
    }).join("");
    var unavailable = C.STORMS.filter(function (s) { return !s.available; });
    return '<div class="cfg-grid"><label for="cfg-storm">Storm event</label><select id="cfg-storm" autocomplete="off">' +
      stormOpts + "</select></div>" +
      '<p class="cfg-note">' + unavailable.map(function (s) { return esc(s.name) + ": no rainfall data available."; }).join(" ") + "</p>";
  }

  function wireSelectors() {
    root.querySelector("#cfg-source").addEventListener("change", function (e) {
      state.source = e.target.value;
      var open = openSections();
      render();
      restoreSections(open);
    });
    root.querySelector("#cfg-bmp").addEventListener("change", function (e) {
      state.bmpBySource[state.source] = e.target.value;
      renderStep2();
      renderStep3();
      renderSummary();
    });
  }

  // ----- Step 2 (per BMP)
  function renderStep2() {
    var b = currentBmp(), v = bmpVals(b), el = root.querySelector("#cfg-step2");
    clearInvalidPrefix("s2:");
    var h = ['<p class="cfg-note"><span class="where">Where:</span> ' + esc(b.location) + "." +
      (b.note ? " " + esc(b.note) : "") + "</p>"];
    if (b.atSource) {
      h.push('<p class="cfg-note at-source">Placed at the runoff source: no distance, slope, groundwater or existing-condition limits apply.</p>');
    }
    if (b.screens.length) h.push('<div class="tile-grid">');
    b.screens.forEach(function (s) {
      var pdef = C.PARAMS[s.param], val = v.screens[s.param], id = "s2:" + s.param;
      var smax = Math.max(pdef.slider[1], val);
      h.push('<div class="field tile" data-param="' + s.param + '">' +
        '<div class="field-head"><label for="f-' + s.param + '">' + esc(pdef.label) + "</label>" +
        '<span class="edited" data-edited-for="' + id + '"' + (same(val, s.def) ? " hidden" : "") + ">edited</span></div>" +
        '<div class="field-row"><span class="op" title="Feasible when the value is ' + esc(s.op) + ' this limit">' + esc(s.op) + "</span>" +
        '<input type="text" inputmode="decimal" id="f-' + s.param + '" data-field="' + id + '" value="' + val + '" autocomplete="off">' +
        '<span class="unit">' + esc(pdef.unit) + "</span></div>" +
        '<input type="range" class="tile-slider" min="' + pdef.slider[0] + '" max="' + smax + '" step="' + pdef.slider[2] + '" value="' + val + '" data-slider="' + id + '" aria-label="' + esc(pdef.label) + ' slider" autocomplete="off">' +
        '<div class="field-meta">Default ' + esc(s.op) + " " + fmt(s.def) + " " + esc(pdef.unit) + "</div>" +
        // Values are deliberately independent per BMP; shared notebook variables are explained under Reference notes.
        '<div class="field-error" data-error-for="' + id + '" hidden></div></div>');
    });
    if (b.screens.length) h.push("</div>");
    if (b.screens.some(function (s) { return s.param === "gw_min"; })) {
      h.push('<p class="cfg-note">Cells without groundwater data pass this limit.</p>');
    }
    if (b.screens.length) {
      h.push('<div class="cfg-actions"><button type="button" class="btn small" id="cfg-reset-bmp" title="Restore the documented feasibility defaults for ' +
        esc(b.name) + " (" + esc(sourceName(b.source)) + ')">Reset this BMP</button></div>');
    }
    el.innerHTML = h.join("");

    renderVarNames(b);
    b.screens.forEach(function (s) { wireScreen(b, s); });
    updateSharedWarnings(b);
    var resetBtn = el.querySelector("#cfg-reset-bmp");
    if (resetBtn) resetBtn.addEventListener("click", function () {
      // Feasibility thresholds only; the storage value belongs to prioritization.
      var keep = bmpVals(b);
      state.bmp[b.id] = freshBmp(b);
      if (b.cistern) state.bmp[b.id].cisternL = keep.cisternL;
      else state.bmp[b.id].depthCm = keep.depthCm;
      renderStep2();
      renderSummary();
      flash(b.name + " (" + sourceName(b.source) + ") feasibility settings restored to defaults.");
    });
    emitStep2();
  }

  // Tell step2.js the selected BMP, its current feasibility values and any invalid entries (not applied).
  function emitStep2() {
    var b = currentBmp();
    var params = b.screens.map(function (s) { return s.param; });
    var invalid = params.filter(function (p) { return state.invalid["s2:" + p]; })
      .map(function (p) { return { key: p, message: state.invalid["s2:" + p] }; });
    var ops = {}, defs = {}, values = {};
    b.screens.forEach(function (s) {  // only this BMP's own feasibility settings
      ops[s.param] = s.op;
      defs[s.param] = s.def;
      values[s.param] = bmpVals(b).screens[s.param];
    });
    document.dispatchEvent(new CustomEvent("place:step2-settings", {
      detail: { bmpId: b.id, bmpName: b.name, sourceName: sourceName(b.source), runnable: !!b.runnable,
                step1: (b.step1 || []).slice(), atSource: !!b.atSource, params: params,
                values: values, defaults: defs, ops: ops, invalid: invalid }
    }));
  }

  function storageField(id, label, val, def, unit, note) {
    var conv = unit === "cm" ? fmt(val / 30.48, 3) + " ft" : fmt(val * 0.0353146667, 1) + " ft³";
    return '<div class="field tile tile-wide">' +
      '<div class="field-head"><label for="f-' + id + '">' + esc(label) + "</label>" +
      '<span class="edited" data-edited-for="' + id + '"' + (same(val, def) ? " hidden" : "") + ">edited</span></div>" +
      '<div class="field-row"><input type="text" inputmode="decimal" id="f-' + id + '" data-field="' + id + '" value="' + val + '" autocomplete="off">' +
      '<span class="unit">' + unit + '</span><span class="conv" data-conv-for="' + id + '">= ' + conv + "</span></div>" +
      '<div class="field-meta">Default ' + fmt(def) + " " + unit + "." + (note ? " " + esc(note) : "") + "</div>" +
      '<div class="field-error" data-error-for="' + id + '" hidden></div></div>';
  }

  function wireScreen(b, s) {
    var id = "s2:" + s.param;
    var box = root.querySelector('[data-field="' + id + '"]');
    var slider = root.querySelector('[data-slider="' + id + '"]');
    function commit(value, fromSlider) {
      var err = validateScreen(b, s.param, value);
      setInvalid(id, err);
      if (err) { emitStep2(); return false; }
      bmpVals(b).screens[s.param] = value;
      if (fromSlider) box.value = String(value);
      else {
        if (value > Number(slider.max)) slider.max = String(value);
        slider.value = String(value);
      }
      root.querySelector('[data-edited-for="' + id + '"]').hidden = same(value, s.def);
      // A change to one end of a distance range may make the other end valid again.
      ["dist_min", "dist_max"].forEach(function (other) {
        if (other !== s.param && state.invalid["s2:" + other]) {
          var ob = root.querySelector('[data-field="s2:' + other + '"]');
          if (ob && !validateScreen(b, other, parseNumber(ob.value))) commitOther(b, other, parseNumber(ob.value));
        }
      });
      updateSharedWarnings(b);
      renderSummary();
      emitStep2();
      return true;
    }
    slider.addEventListener("input", function () {
      if (!commit(Number(slider.value), true)) slider.value = String(bmpVals(b).screens[s.param]);
    });
    box.addEventListener("input", function () { commit(parseNumber(box.value), false); });
  }

  function commitOther(b, param, value) {
    bmpVals(b).screens[param] = value;
    setInvalid("s2:" + param, null);
    var sl = root.querySelector('[data-slider="s2:' + param + '"]');
    if (sl) sl.value = String(value);
    var def = b.screens.filter(function (x) { return x.param === param; })[0].def;
    root.querySelector('[data-edited-for="s2:' + param + '"]').hidden = same(value, def);
  }

  function wireStorage(b) {
    var id = b.cistern ? "s2:cistern" : "s2:depth";
    var box = root.querySelector('[data-field="' + id + '"]');
    var def = b.cistern ? C.CISTERN_LITERS : C.DEPTH_CM[b.depthType];
    box.addEventListener("input", function () {
      var value = parseNumber(box.value);
      var err = !isFinite(value) ? "Enter a number." : value <= 0 ? "Must be greater than 0." : null;
      setInvalid(id, err);
      if (err) return;
      if (b.cistern) bmpVals(b).cisternL = value;
      else bmpVals(b).depthCm = value;
      root.querySelector('[data-edited-for="' + id + '"]').hidden = same(value, def);
      root.querySelector('[data-conv-for="' + id + '"]').textContent = "= " +
        (b.cistern ? fmt(value * 0.0353146667, 1) + " ft³" : fmt(value / 30.48, 3) + " ft");
      renderSummary();
    });
  }

  // Warn when a value differs from other BMPs that share the same Step 2 notebook variable.
  function updateSharedWarnings(b) {
    b.screens.forEach(function (s) {
      var el = root.querySelector('[data-shared-for="' + s.param + '"]');
      if (!el) return;
      var mine = bmpVals(b).screens[s.param], others = [];
      C.BMPS.forEach(function (o) {
        if (o.id === b.id) return;
        o.screens.forEach(function (os) {
          if (os.notebookVar !== s.notebookVar) return;
          var val = state.bmp[o.id] ? state.bmp[o.id].screens[os.param] : os.def;
          if (!same(val, mine)) others.push(o.name + " " + fmt(val));
        });
      });
      el.hidden = !others.length;
      el.textContent = others.length ? "Other " + sourceName(b.source).toLowerCase() + " BMPs that share this setting use " + others.join(", ") + ". See Reference notes." : "";
    });
  }

  // ----- Step 3 (shared). Not implemented yet: the controls are kept (configuration code preserved) but disabled.
  function renderStep3() {
    var b = currentBmp(), v = bmpVals(b), el = root.querySelector("#cfg-step3");
    clearInvalidPrefix("s3:");
    clearInvalidPrefix("s2:cistern");
    clearInvalidPrefix("s2:depth");
    var ahp = ahpWeights(), applied = bmpWeights(b, ahp.weights);
    var h = ['<p class="cfg-note not-impl-note">These settings, including storm event and storage, do not affect feasibility.</p>',
      '<fieldset class="cfg-disabled" disabled>'];
    h.push(stormHtml());
    // Storage used by Step 3 storage adequacy (per BMP).
    if (b.cistern) {
      h.push(storageField("s2:cistern", "Cistern capacity", v.cisternL, C.CISTERN_LITERS, "L",
        "Used instead of a storage depth."));
    } else {
      h.push(storageField("s2:depth", "Storage depth", v.depthCm, C.DEPTH_CM[b.depthType], "cm", ""));
    }
    h.push('<p class="cfg-note">Each criterion is rated Low, Moderate or High using two break values (B1, B2). These settings apply to all BMPs.</p>');
    C.CRITERIA.forEach(function (c) {
      var lim = state.step3.limits[c.key], excluded = applied[c.key] === null;
      h.push('<div class="crit' + (excluded ? " excluded" : "") + '" data-crit="' + c.key + '">' +
        '<div class="crit-head"><span class="crit-name">' + esc(c.name) + "</span>" +
        '<span class="crit-weight" data-weight-for="' + c.key + '">' + (excluded ? "excluded" : fmt(applied[c.key] * 100, 1) + "%") + "</span></div>" +
        (excluded ? '<div class="field-meta">Not used for this BMP.</div>' : "") +
        '<div class="crit-breaks">' +
        breakInput(c, 0, lim[0]) + breakInput(c, 1, lim[1]) + '<span class="unit">' + esc(c.unit) + "</span>" +
        '<span class="edited" data-edited-for="s3:' + c.key + '"' + (same(lim[0], c.def[0]) && same(lim[1], c.def[1]) ? " hidden" : "") + ">edited</span></div>" +
        '<div class="crit-classes" data-classes-for="' + c.key + '">' + classesHtml(c) + "</div>" +
        (c.note ? '<div class="field-meta">' + esc(c.note) + "</div>" : "") +
        '<div class="field-error" data-error-for="s3:' + c.key + ':0" hidden></div>' +
        '<div class="field-error" data-error-for="s3:' + c.key + ':1" hidden></div></div>');
    });
    h.push('<details class="cfg-sub"><summary>Criterion importance (AHP comparisons)</summary>' +
      '<p class="cfg-note">How much more important the first criterion is than the second, from 1/9 to 9. Fractions such as 1/3 are accepted. The weights above are calculated from these.</p><div class="ahp-grid">');
    for (var i = 0; i < CRIT_KEYS.length; i++) {
      for (var j = i + 1; j < CRIT_KEYS.length; j++) {
        var key = CRIT_KEYS[i] + "|" + CRIT_KEYS[j], id = "s3:ahp:" + key, val = state.step3.ahp[key];
        h.push('<label class="ahp-pair"><span>' + esc(C.CRITERIA[i].short) + " / " + esc(C.CRITERIA[j].short) + "</span>" +
          '<input type="text" inputmode="decimal" data-field="' + id + '" data-ahp="' + key + '" value="' + ahpText(val) + '" autocomplete="off"' +
          (same(val, C.AHP_DEFAULT[key]) ? "" : ' class="is-edited"') + "></label>" +
          '<div class="field-error ahp-error" data-error-for="' + id + '" hidden></div>');
      }
    }
    h.push("</div></details>");
    h.push('<div class="cr" data-cr>' + crHtml(ahp) + "</div>");
    h.push('<div class="cfg-sub-static"><div class="crit-name">Final priority classes</div><ul class="plain">' +
      C.PRIORITY_CLASSES.map(function (p) { return "<li><b>" + esc(p.name) + "</b>: " + esc(p.rule) + "</li>"; }).join("") +
      '</ul><div class="field-meta">Fixed; not editable. See Reference notes.</div></div>');
    h.push('<div class="cfg-actions"><button type="button" class="btn small" id="cfg-reset-step3">Reset prioritization</button></div>');
    h.push("</fieldset>");
    el.innerHTML = h.join("");

    el.querySelector("#cfg-storm").addEventListener("change", function (e) {
      state.storm = e.target.value;
      renderSummary();
    });
    wireStorage(b);

    el.querySelectorAll("input[data-break]").forEach(function (inp) {
      inp.addEventListener("input", function () {
        var c = C.CRITERIA.filter(function (x) { return x.key === inp.dataset.crit; })[0], idx = Number(inp.dataset.break);
        var fid = "s3:" + c.key + ":" + idx, value = parseNumber(inp.value), err = validateBreak(c, idx, value);
        setInvalid(fid, err);
        if (err) return;
        state.step3.limits[c.key][idx] = value;
        // The other break may now be valid again.
        var otherId = "s3:" + c.key + ":" + (1 - idx);
        if (state.invalid[otherId]) {
          var ob = el.querySelector('[data-field="' + otherId + '"]'), ov = parseNumber(ob.value);
          if (!validateBreak(c, 1 - idx, ov)) { state.step3.limits[c.key][1 - idx] = ov; setInvalid(otherId, null); }
        }
        var lim = state.step3.limits[c.key];
        el.querySelector('[data-classes-for="' + c.key + '"]').innerHTML = classesHtml(c);
        el.querySelector('[data-edited-for="s3:' + c.key + '"]').hidden = same(lim[0], c.def[0]) && same(lim[1], c.def[1]);
        renderSummary();
      });
    });
    el.querySelectorAll("input[data-ahp]").forEach(function (inp) {
      inp.addEventListener("input", function () {
        var key = inp.dataset.ahp, id = "s3:ahp:" + key, value = parseNumber(inp.value);
        var err = !isFinite(value) ? "Enter a number or fraction." : (value < 1 / 9 - 1e-9 || value > 9 + 1e-9) ? "Use a value from 1/9 to 9." : null;
        setInvalid(id, err);
        if (err) return;
        state.step3.ahp[key] = value;
        inp.classList.toggle("is-edited", !same(value, C.AHP_DEFAULT[key]));
        updateWeights();
        renderSummary();
      });
    });
    el.querySelector("#cfg-reset-step3").addEventListener("click", function () {
      var subOpen = el.querySelector("details.cfg-sub").open;
      state.step3 = freshStep3();
      renderStep3();
      el.querySelector("details.cfg-sub").open = subOpen;
      renderSummary();
      flash("Prioritization settings restored to defaults.");
    });
  }

  function breakInput(c, idx, val) {
    return '<label class="brk">B' + (idx + 1) + ' <input type="text" inputmode="decimal" data-field="s3:' + c.key + ":" + idx +
      '" data-crit="' + c.key + '" data-break="' + idx + '" value="' + val + '" autocomplete="off" aria-label="' + esc(c.name) + " break " + (idx + 1) + '"></label>';
  }

  function classesHtml(c) {
    var lim = state.step3.limits[c.key];
    var t = function (r) { return r.replace("B1", fmt(lim[0])).replace("B2", fmt(lim[1])); };
    var labels = ["Low", "Moderate", "High"];
    return c.rule.map(function (r, i) { return '<span class="cls cls-' + i + '">' + labels[i] + " " + esc(t(r)) + "</span>"; }).join("");
  }

  function ahpText(v) {
    if (v >= 1) return String(Math.round(v * 1e6) / 1e6);
    var inv = 1 / v;
    return Math.abs(inv - Math.round(inv)) < 1e-6 ? "1/" + Math.round(inv) : String(Math.round(v * 1e6) / 1e6);
  }

  function crHtml(ahp) {
    var ok = ahp.cr < 0.10;
    return '<span class="cr-badge' + (ok ? "" : " warn") + '">CR ' + ahp.cr.toFixed(3) + "</span> " +
      (ok ? "Consistent (consistency ratio below 0.10)." : "Inconsistent comparisons (consistency ratio 0.10 or more): review the judgments.");
  }

  function updateWeights() {
    var b = currentBmp(), ahp = ahpWeights(), applied = bmpWeights(b, ahp.weights);
    CRIT_KEYS.forEach(function (k) {
      var el = root.querySelector('[data-weight-for="' + k + '"]');
      if (el) el.textContent = applied[k] === null ? "excluded" : fmt(applied[k] * 100, 1) + "%";
    });
    root.querySelector("[data-cr]").innerHTML = crHtml(ahp);
  }

  // ----- Step 1 (shared)
  function renderStep1() {
    var el = root.querySelector("#cfg-step1");
    clearInvalidPrefix("s1:");
    var infoOpen = !!(root.querySelector("#s1-info") && !root.querySelector("#s1-info").hidden);
    function defText(f) { return (f.op ? f.op + " " : "") + fmt(f.def) + " " + f.unit; }
    el.innerHTML =
      '<p class="cfg-note">Maps existing site conditions. Required before running BMPs that use pervious areas.</p>' +
      '<div class="s1-head"><span class="s1-title" id="s1-title">Characterization thresholds</span>' +
      '<button type="button" class="info-btn" id="s1-info-btn" aria-controls="s1-info" aria-expanded="' + infoOpen +
      '" aria-label="About these settings and their defaults" title="About these settings and their defaults">i</button></div>' +
      '<div class="s1-info" id="s1-info"' + (infoOpen ? "" : " hidden") + '><dl>' + C.STEP1.map(function (f) {
        return "<div><dt>" + esc(f.label) + "</dt><dd>Default " + esc(defText(f)) + ". " + esc(f.help) + "</dd></div>";
      }).join("") + "</dl>" +
      "<p>Feasibility uses the residual pervious areas for every BMP except the at-source ones (green roof, rainwater " +
      "harvesting, pervious pavement), which do not need existing conditions. Site BMPs also use the riparian areas for " +
      "their riparian setback. Changing these settings makes earlier feasibility results outdated.</p>" +
      "<p>Buffers are in feet; thresholds count only cells strictly above the value. Buffers are limited to " +
      '<span id="s1-buffer-max">' + C.STEP1[0].max.toLocaleString("en-US") + "</span> ft " +
      "(processing limit of this prototype) and canopy to 100%. Defaults are the values in the Step 1 notebook.</p></div>" +
      '<div class="s1-grid" role="group" aria-labelledby="s1-title">' + C.STEP1.map(function (f) {
        var id = "s1:" + f.key, val = state.step1[f.key];
        var tip = f.label + ". Default " + defText(f) + ". " + f.help;
        return '<div class="s1-cell"><label for="f-' + f.key + '" title="' + esc(tip) + '">' + esc(f.short || f.label) + "</label>" +
          '<div class="s1-value">' + (f.op ? '<span class="op" title="Counted where the value is greater than this threshold">' + esc(f.op) + "</span>"
            : '<span class="op" aria-hidden="true"></span>') +
          '<input type="text" inputmode="decimal" id="f-' + f.key + '" data-field="' + id + '" value="' + val + '" autocomplete="off"' +
          (same(val, f.def) ? "" : ' class="is-edited"') + ' aria-describedby="s1-meta-' + f.key + '">' +
          '<span class="unit">' + esc(f.unit) + "</span></div>" +
          '<div class="s1-meta" id="s1-meta-' + f.key + '"><span class="edited" data-edited-for="' + id + '"' +
          (same(val, f.def) ? " hidden" : "") + ">Edited · default " + esc(defText(f)) + "</span></div>" +
          '<div class="field-error" data-error-for="' + id + '" hidden></div></div>';
      }).join("") + "</div>";
    el.querySelector("#s1-info-btn").addEventListener("click", function () {
      var box = el.querySelector("#s1-info"), btn = el.querySelector("#s1-info-btn");
      box.hidden = !box.hidden;
      btn.setAttribute("aria-expanded", String(!box.hidden));
    });
    C.STEP1.forEach(function (f) {
      var id = "s1:" + f.key, inp = el.querySelector('[data-field="' + id + '"]');
      inp.addEventListener("input", function () {
        var v = parseNumber(inp.value);
        var err = !isFinite(v) ? "Enter a number." : v < 0 ? "Must be 0 or more." : (f.max != null && v > f.max)
          ? "Cannot exceed " + fmt(f.max) + " " + f.unit + (f.maxReason ? " (" + f.maxReason + ")" : "") + "." : null;
        setInvalid(id, err);
        if (!err) {
          state.step1[f.key] = v;
          el.querySelector('[data-edited-for="' + id + '"]').hidden = same(v, f.def);
          inp.classList.toggle("is-edited", !same(v, f.def));
          renderSummary();
        }
        emitStep1();
      });
    });
  }

  // The Reset button lives in step1.js's action row next to Run.
  document.addEventListener("place:step1-reset", function () {
    state.step1 = freshStep1();
    renderStep1();
    renderSummary();
    emitStep1();
    flash("Existing-condition settings restored to defaults.");
  });

  // Tell step1.js the current Step 1 values and whether any typed entry is invalid (not applied).
  function emitStep1() {
    var invalid = Object.keys(state.invalid).filter(function (k) { return k.indexOf("s1:") === 0; })
      .map(function (k) { return { key: k.slice(3), message: state.invalid[k] }; });
    document.dispatchEvent(new CustomEvent("place:step1-settings", {
      detail: { values: JSON.parse(JSON.stringify(state.step1)), invalid: invalid }
    }));
  }

  function clearInvalidPrefix(prefix) {
    Object.keys(state.invalid).forEach(function (k) { if (k.indexOf(prefix) === 0) delete state.invalid[k]; });
  }

  // ----- Summary
  function editedCount() {
    var n = 0;
    Object.keys(state.bmp).forEach(function (id) {
      var b = BY_ID[id], v = state.bmp[id];
      b.screens.forEach(function (s) { if (!same(v.screens[s.param], s.def)) n++; });
      if (b.cistern ? !same(v.cisternL, C.CISTERN_LITERS) : !same(v.depthCm, C.DEPTH_CM[b.depthType])) n++;
    });
    C.STEP1.forEach(function (f) { if (!same(state.step1[f.key], f.def)) n++; });
    C.CRITERIA.forEach(function (c) {
      var l = state.step3.limits[c.key];
      if (!same(l[0], c.def[0])) n++;
      if (!same(l[1], c.def[1])) n++;
    });
    Object.keys(C.AHP_DEFAULT).forEach(function (k) { if (!same(state.step3.ahp[k], C.AHP_DEFAULT[k])) n++; });
    return n;
  }

  function renderSummary() {
    var b = currentBmp(), v = bmpVals(b), el = root.querySelector("#cfg-summary");
    var storm = C.STORMS.filter(function (s) { return s.id === state.storm; })[0];
    var ahp = ahpWeights(), applied = bmpWeights(b, ahp.weights);
    var both = v.screens.dist_min != null && v.screens.dist_max != null;
    var screens = b.screens.filter(function (s) { return !(both && s.param === "dist_max"); }).map(function (s) {
      if (both && s.param === "dist_min") return "Distance > " + fmt(v.screens.dist_min) + " and < " + fmt(v.screens.dist_max) + " ft";
      return C.PARAMS[s.param].label.replace(", min", "").replace(", max", "").replace("Distance from source", "Distance") +
        " " + s.op + " " + fmt(v.screens[s.param]) + " " + C.PARAMS[s.param].unit;
    });
    var storage = b.cistern ? "cistern " + fmt(v.cisternL) + " L" : "storage depth " + fmt(v.depthCm) + " cm";
    var weights = C.CRITERIA.filter(function (c) { return applied[c.key] !== null; })
      .map(function (c) { return c.short + " " + fmt(applied[c.key] * 100, 1) + "%"; });
    var invalid = Object.keys(state.invalid).length, edited = editedCount();
    el.innerHTML = '<div class="crit-name">Current configuration</div><dl class="sum">' +
      "<div><dt>BMP</dt><dd>" + esc(sourceName(b.source)) + " → " + esc(b.name) + "</dd></div>" +
      "<div><dt>Feasibility</dt><dd>" + esc(screens.length ? screens.join("; ") : "at source, no thresholds") + "</dd></div>" +
      "<div><dt>Prioritization</dt><dd>Not implemented yet. " + esc(storm.name) + " storm; " + esc(storage) + "; weights " +
      esc(weights.join(", ")) + " (CR " + ahp.cr.toFixed(3) + ")</dd></div>" +
      "<div><dt>Changes</dt><dd>" + (edited ? edited + (edited === 1 ? " value differs" : " values differ") + " from defaults" : "All documented defaults") + "</dd></div>" +
      "</dl>" +
      (invalid ? '<div class="field-error">' + invalid + " invalid entr" + (invalid === 1 ? "y is" : "ies are") + " not applied; the last valid value is used.</div>" : "");
  }

  // Implementation names, shown only under Reference notes.
  function renderVarNames(b) {
    var el = root.querySelector("#cfg-varnames");
    if (!el) return;
    var items = b.screens.map(function (s) { return C.PARAMS[s.param].label + ": " + s.notebookVar + " (Step 2 notebook)"; });
    items.push(b.cistern ? "Cistern capacity: LITERS_PER_CISTERN (Step 3 notebook)"
      : "Storage depth: DEPTH_CM[\"" + b.depthType + "\"] → BMP_STORAGE_DEPTH_FT[\"" + b.id + "\"] (Step 3 notebook)");
    items.push("Priority breaks: STEP3_THRESHOLDS; comparisons: AHP_MATRIX (Step 3 notebook)");
    items.push("Existing conditions: " + C.STEP1.map(function (f) { return f.key; }).join(", ") + " (Step 1 notebook)");
    el.innerHTML = '<li class="muted">For ' + esc(b.name) + " (" + esc(sourceName(b.source)) + "):</li>" +
      items.map(function (t) { return "<li>" + esc(t) + "</li>"; }).join("");
  }

  var flashTimer = null;
  function flash(text) {
    var el = document.getElementById("cfg-flash");
    if (!el) return;
    el.textContent = text;
    el.hidden = false;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(function () { el.hidden = true; }, 3500);
  }

  resetAll();
  render();

  // Read-only handle for testing and debugging.
  window.giPlaceConfig = {
    state: function () { return JSON.parse(JSON.stringify(state)); },
    weights: function () { return ahpWeights(); }
  };
})();
