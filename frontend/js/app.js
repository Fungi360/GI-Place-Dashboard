/* GI PLACE dashboard: basemaps, project boundary (Stage A); rectangle selection and area (Stage B). */
(function () {
  "use strict";

  // Approximate Lee County extent, used only until the real boundary arrives.
  var LEE_COUNTY_FALLBACK = L.latLngBounds([26.31, -82.27], [26.79, -81.56]);
  var BOUNDARY_COLOR = "#ffd400";
  var SELECTION_COLOR = "#1d64d8";
  var MIN_DRAG_PX = 6;

  var els = {
    status: document.getElementById("status"),
    statusText: document.getElementById("status-text"),
    error: document.getElementById("error"),
    errorText: document.getElementById("error-text"),
    retry: document.getElementById("retry"),
    tileWarning: document.getElementById("tile-warning"),
    toggleBoundary: document.getElementById("toggle-boundary"),
    area: document.getElementById("fact-area"),
    source: document.getElementById("fact-source"),
    crs: document.getElementById("fact-crs"),
    method: document.getElementById("fact-method"),
    btnDraw: document.getElementById("btn-draw"),
    btnReplace: document.getElementById("btn-replace"),
    btnClear: document.getElementById("btn-clear"),
    drawHint: document.getElementById("draw-hint"),
    drawBanner: document.getElementById("draw-banner"),
    resFull: document.getElementById("res-full"),
    resInside: document.getElementById("res-inside"),
    resProgress: document.getElementById("res-progress"),
    resMessage: document.getElementById("res-message"),
    resError: document.getElementById("res-error"),
    resErrorText: document.getElementById("res-error-text"),
    resRetry: document.getElementById("res-retry"),
    selSummary: document.getElementById("sel-summary"),
    selSummaryText: document.getElementById("sel-summary-text")
  };

  // Safari restores form state on reload; start from the intended defaults every time.
  els.toggleBoundary.checked = true;
  document.querySelector('input[name="basemap"][value="street"]').checked = true;

  // zoomSnap 0.25 lets fitBounds frame the study area closely instead of jumping a whole zoom level.
  var map = L.map("map", { zoomControl: false, zoomSnap: 0.25, zoomDelta: 0.5, wheelPxPerZoomLevel: 90 });
  // Framing needs a sized container: fitBounds on a 0 x 0 map (page opened in a hidden or collapsed pane)
  // zooms to the maximum level. Until the map has a size, keep only the latest framing request and apply
  // it from the resize handler below.
  var pendingFrame = null;
  function hasSize() {
    var s = map.invalidateSize(false).getSize();
    return s.x > 0 && s.y > 0;
  }
  function frameWhenSized(fn) {
    if (hasSize()) { pendingFrame = null; fn(); } else { pendingFrame = fn; }
  }
  function applyPendingFrame() {
    if (pendingFrame && hasSize()) { var fn = pendingFrame; pendingFrame = null; fn(); }
  }
  map.setView([26.55, -81.8], 10);  // any valid view; replaced by the framing below once sized
  frameWhenSized(function () { map.fitBounds(LEE_COUNTY_FALLBACK); });
  L.control.zoom({ position: "topleft" }).addTo(map);
  L.control.scale({ position: "bottomleft", metric: true, imperial: true }).addTo(map);

  // Draw order: basemap tiles < GIS rasters < GIS vectors < existing-condition results < feasibility results
  // < study boundary < selection.
  map.createPane("gisRasterPane").style.zIndex = 410;
  map.createPane("gisVectorPane").style.zIndex = 420;
  map.createPane("step1Pane").style.zIndex = 430;
  map.createPane("step2Pane").style.zIndex = 440;
  map.createPane("boundaryPane").style.zIndex = 450;
  map.createPane("selectionPane").style.zIndex = 550;

  // ---- Basemaps (no API keys required) ----
  var basemaps = {
    street: L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }),
    satellite: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
        maxZoom: 19,
        attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics, and the GIS User Community"
      })
  };
  var activeBasemap = null;
  var tileErrors = 0;

  function setBasemap(key) {
    if (activeBasemap) map.removeLayer(activeBasemap);
    activeBasemap = basemaps[key];
    tileErrors = 0;
    els.tileWarning.hidden = true;
    activeBasemap.addTo(map);
    activeBasemap.bringToBack();
  }

  Object.keys(basemaps).forEach(function (key) {
    basemaps[key].on("tileerror", function () {
      if (basemaps[key] !== activeBasemap) return;
      tileErrors += 1;
      if (tileErrors >= 4) els.tileWarning.hidden = false;
    });
    basemaps[key].on("tileload", function () {
      if (basemaps[key] !== activeBasemap) return;
      tileErrors = 0;
      els.tileWarning.hidden = true;
    });
  });

  document.querySelectorAll('input[name="basemap"]').forEach(function (input) {
    input.addEventListener("change", function () { if (input.checked) setBasemap(input.value); });
  });
  setBasemap("street");

  // ---- Zoom buttons (study area, selection) ----
  var TextButton = L.Control.extend({
    options: { position: "topleft", text: "", title: "", className: "", onClick: null },
    onAdd: function () {
      var div = L.DomUtil.create("div", "leaflet-bar leaflet-control text-button " + this.options.className);
      var a = L.DomUtil.create("a", "disabled", div);
      a.href = "#";
      a.setAttribute("role", "button");
      a.setAttribute("aria-disabled", "true");
      a.title = this.options.title;
      a.textContent = this.options.text;
      L.DomEvent.disableClickPropagation(div);
      var onClick = this.options.onClick;
      L.DomEvent.on(a, "click", function (e) {
        L.DomEvent.preventDefault(e);
        if (!a.classList.contains("disabled")) onClick();
      });
      this._link = a;
      return div;
    },
    setEnabled: function (on) {
      this._link.classList.toggle("disabled", !on);
      this._link.setAttribute("aria-disabled", on ? "false" : "true");
    }
  });

  var studyBounds = null;
  var zoomStudy = new TextButton({ text: "Zoom to study area", title: "Zoom to the project / study boundary",
    className: "zoom-study", onClick: zoomToStudyArea }).addTo(map);
  var zoomSelection = new TextButton({ text: "Zoom to selection", title: "Zoom to the selected rectangle",
    className: "zoom-selection", onClick: zoomToSelection }).addTo(map);

  function zoomToStudyArea() {
    if (studyBounds) map.fitBounds(studyBounds, { padding: [20, 20] });
  }

  function zoomToSelection() {
    if (selection) map.fitBounds(selection.bounds, { padding: [30, 30] });
  }

  // ---- Legend ----
  var legend = L.control({ position: "bottomright" });
  legend.onAdd = function () {
    var div = L.DomUtil.create("div", "legend");
    div.innerHTML = '<span class="legend-swatch"></span>Project / study boundary';
    return div;
  };

  // ---- Boundary ----
  // A dark halo under the yellow line keeps it readable on both light streets and dark imagery.
  var boundaryLayer = null;

  function buildBoundaryLayer(geojson) {
    var halo = L.geoJSON(geojson, {
      pane: "boundaryPane",
      interactive: false,
      style: { color: "#1b1b1b", weight: 6, opacity: 0.55, fill: false, lineJoin: "round" }
    });
    var line = L.geoJSON(geojson, {
      pane: "boundaryPane",
      interactive: false,
      style: { color: BOUNDARY_COLOR, weight: 3, opacity: 1, fill: false, lineJoin: "round" }
    });
    return L.featureGroup([halo, line]);
  }

  function showStatus(text) {
    els.statusText.textContent = text;
    els.status.hidden = false;
  }

  function showError(message) {
    els.status.hidden = true;
    els.errorText.textContent = message;
    els.error.hidden = false;
    els.area.textContent = "Unavailable";
  }

  function formatAcres(acres) {
    var digits = acres < 10 ? 2 : acres < 1000 ? 1 : 0;
    return acres.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }) + " acres";
  }

  function readJson(res) {
    return res.json().catch(function () { return {}; }).then(function (body) {
      if (!res.ok) throw new Error(body.error || ("Server responded " + res.status + "."));
      return body;
    });
  }

  function serverUnreachable(err) {
    if (err && err.name === "AbortError") throw err;
    throw new Error("The dashboard server is not reachable. Check your connection and try again in a moment.");
  }

  function loadBoundary() {
    els.error.hidden = true;
    showStatus("Loading project boundary…");
    els.area.textContent = "Loading…";

    fetch("api/boundary", { headers: { Accept: "application/json" } })
      .catch(serverUnreachable)
      .then(readJson)
      .then(function (data) {
        if (!data.features || !data.features.length) throw new Error("The boundary contains no features.");
        if (boundaryLayer) map.removeLayer(boundaryLayer);
        boundaryLayer = buildBoundaryLayer(data);
        studyBounds = boundaryLayer.getBounds();
        if (els.toggleBoundary.checked) {
          boundaryLayer.addTo(map);
          if (!legend._map) legend.addTo(map);
        }

        var meta = data.metadata || {};
        els.area.textContent = formatAcres(meta.area_acres);
        els.source.textContent = meta.source_file || "—";
        els.crs.textContent = meta.source_crs || "—";
        els.crs.title = meta.source_crs_name || "";
        els.method.textContent = meta.area_method || "—";

        els.toggleBoundary.disabled = false;
        zoomStudy.setEnabled(true);
        boundaryReady = true;
        updateSelectionButtons();
        els.status.hidden = true;
        frameWhenSized(zoomToStudyArea);
      })
      .catch(function (err) {
        showError(err && err.message ? err.message : String(err));
      });
  }

  els.toggleBoundary.addEventListener("change", function () {
    if (!boundaryLayer) return;
    if (els.toggleBoundary.checked) {
      boundaryLayer.addTo(map);
      if (!legend._map) legend.addTo(map);
    } else {
      map.removeLayer(boundaryLayer);
      legend.remove();
    }
  });
  els.retry.addEventListener("click", loadBoundary);

  // ---- Rectangle selection ----
  // One committed selection at most. A new drawing only replaces it once the drag completes;
  // Escape (or Clear) during drawing leaves the committed selection untouched (Clear then removes it).
  var boundaryReady = false;
  var selection = null;     // { bounds: L.LatLngBounds, layer: L.Rectangle }
  var drawing = false;
  var drag = null;          // { start: L.LatLng, startPt: L.Point, preview: L.Rectangle, pointerId }
  var requestSeq = 0;       // increments on every new request or reset; stale responses are ignored
  var selectionVersion = 0; // increments whenever the committed selection changes or is cleared
  var suppressClicksUntil = 0;
  var inflight = null;      // AbortController for the current request
  var mapEl = document.getElementById("map");

  var SELECTION_STYLE = { pane: "selectionPane", interactive: false, color: SELECTION_COLOR, weight: 2.5, opacity: 1, fillColor: SELECTION_COLOR, fillOpacity: 0.12 };
  var PREVIEW_STYLE = { pane: "selectionPane", interactive: false, color: SELECTION_COLOR, weight: 2, opacity: 0.9, dashArray: "6 4", fillColor: SELECTION_COLOR, fillOpacity: 0.06 };

  function updateSelectionButtons() {
    zoomSelection.setEnabled(!!selection);
    els.btnDraw.disabled = !boundaryReady || drawing || !!selection;
    els.btnReplace.disabled = !boundaryReady || drawing || !selection;
    els.btnClear.disabled = !selection && !drawing;
    els.btnDraw.classList.toggle("primary", !selection);
    els.btnReplace.classList.toggle("primary", !!selection);
  }

  function setHint() {
    if (drawing) {
      els.drawHint.textContent = selection
        ? "Drag on the map to draw the replacement. Esc cancels and keeps the current rectangle."
        : "Drag on the map to draw a rectangle. Press Esc to cancel.";
    } else {
      els.drawHint.textContent = selection
        ? "Replace or clear the selection with the buttons above."
        : "Draw a rectangle on the map to measure its area.";
    }
    els.drawHint.classList.toggle("active", drawing);
    els.drawBanner.hidden = !drawing;
  }

  function startDrawing() {
    if (drawing || !boundaryReady) return;
    drawing = true;
    map.dragging.disable();
    map.boxZoom.disable();
    map.doubleClickZoom.disable();
    mapEl.classList.add("drawing");
    updateSelectionButtons();
    setHint();
    mapEl.focus({ preventScroll: true });
  }

  function stopDrawing() {
    if (drag) {
      map.removeLayer(drag.preview);
      if (mapEl.hasPointerCapture && mapEl.hasPointerCapture(drag.pointerId)) mapEl.releasePointerCapture(drag.pointerId);
      drag = null;
    }
    drawing = false;
    map.dragging.enable();
    map.boxZoom.enable();
    map.doubleClickZoom.enable();
    mapEl.classList.remove("drawing");
    updateSelectionButtons();
    setHint();
  }

  function discardDrag() {
    if (!drag) return;
    map.removeLayer(drag.preview);
    drag = null;
  }

  function onPointerDown(e) {
    if (!drawing || e.button !== 0) return;
    if (e.target.closest && e.target.closest(".leaflet-control")) return;
    // A previous drag whose pointerup never arrived must not block a new one.
    discardDrag();
    var start = map.mouseEventToLatLng(e);
    drag = {
      start: start,
      startPt: map.mouseEventToContainerPoint(e),
      preview: L.rectangle(L.latLngBounds(start, start), PREVIEW_STYLE).addTo(map),
      pointerId: e.pointerId
    };
    mapEl.setPointerCapture(e.pointerId);
    e.preventDefault();
    e.stopPropagation();
  }

  function onPointerMove(e) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    drag.preview.setBounds(L.latLngBounds(drag.start, map.mouseEventToLatLng(e)));
  }

  function onPointerUp(e) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    var endPt = map.mouseEventToContainerPoint(e);
    var bounds = L.latLngBounds(drag.start, map.mouseEventToLatLng(e));
    var tooSmall = Math.abs(endPt.x - drag.startPt.x) < MIN_DRAG_PX || Math.abs(endPt.y - drag.startPt.y) < MIN_DRAG_PX;
    map.removeLayer(drag.preview);
    mapEl.releasePointerCapture(e.pointerId);
    drag = null;
    if (tooSmall) {
      els.drawHint.textContent = "That was a click. Press and drag to draw a rectangle, or Esc to cancel.";
      return;
    }
    stopDrawing();
    commitSelection(bounds);
  }

  // The selection's light fill would tint GIS overlays, so only its outline is drawn while any are shown.
  var extraOverlayChecks = [];  // added by step1.js and step2.js: "does this module show an overlay?"
  function updateSelectionFill() {
    var any = gis.anyOverlay() || extraOverlayChecks.some(function (fn) { return fn(); });
    if (selection) selection.layer.setStyle({ fillOpacity: any ? 0 : SELECTION_STYLE.fillOpacity });
  }

  // Selection events for other modules (step1.js). `version` identifies one committed selection.
  function emitSelection(kind, extra) {
    var b = selection && selection.bounds;
    document.dispatchEvent(new CustomEvent("place:selection", { detail: Object.assign({
      kind: kind, version: selectionVersion,
      bounds: b ? { west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() } : null
    }, extra || {}) }));
  }

  function commitSelection(bounds) {
    if (selection) map.removeLayer(selection.layer);
    selection = { bounds: bounds, layer: L.rectangle(bounds, SELECTION_STYLE).addTo(map) };
    selectionVersion += 1;
    suppressClicksUntil = Date.now() + 400;  // the click that ends a drag must not open a feature popup
    updateSelectionButtons();
    setHint();
    requestArea();
    gis.onSelectionChanged();
    emitSelection("changed");
  }

  function clearSelection() {
    if (drawing) stopDrawing();
    if (selection) map.removeLayer(selection.layer);
    selection = null;
    selectionVersion += 1;
    resetResults();
    updateSelectionButtons();
    setHint();
    gis.onSelectionCleared();
    emitSelection("cleared");
  }

  // ---- Area results ----
  function abortInflight() {
    requestSeq += 1;
    if (inflight) inflight.abort();
    inflight = null;
  }

  // Compact summary shown above the tabs, so the acreage stays visible on every tab.
  function setSelectionSummary(text, empty) {
    els.selSummaryText.textContent = text;
    els.selSummary.classList.toggle("empty", !!empty);
  }

  function resetResults() {
    abortInflight();
    els.resFull.textContent = "—";
    els.resInside.textContent = "—";
    els.resProgress.hidden = true;
    els.resMessage.hidden = true;
    els.resError.hidden = true;
    setSelectionSummary("None yet", true);
  }

  function requestArea() {
    if (!selection) return;
    resetResults();
    var seq = requestSeq;
    var b = selection.bounds;
    var body = { west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() };
    var controller = "AbortController" in window ? new AbortController() : null;
    inflight = controller;
    els.resFull.textContent = "…";
    els.resInside.textContent = "…";
    els.resProgress.hidden = false;
    setSelectionSummary("Calculating…", true);

    fetch("api/selection/area", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
      signal: controller ? controller.signal : undefined
    })
      .catch(serverUnreachable)
      .then(readJson)
      .then(function (data) {
        if (seq !== requestSeq) return;  // selection changed or was cleared meanwhile
        inflight = null;
        showResults(data);
        emitSelection("area", { relation: data.relation, insideAcres: data.inside_acres });
      })
      .catch(function (err) {
        if (seq !== requestSeq || (err && err.name === "AbortError")) return;
        inflight = null;
        els.resProgress.hidden = true;
        els.resFull.textContent = "—";
        els.resInside.textContent = "—";
        els.resErrorText.textContent = "Area calculation failed: " + (err && err.message ? err.message : String(err));
        els.resError.hidden = false;
        setSelectionSummary("Area unavailable (see Site)", true);
      });
  }

  function showResults(data) {
    els.resProgress.hidden = true;
    els.resFull.textContent = formatAcres(data.full_acres);
    els.resInside.textContent = formatAcres(data.inside_acres);
    var msg;
    if (data.relation === "inside") {
      msg = "The selection lies entirely inside the study boundary.";
    } else if (data.relation === "partial") {
      var pct = data.inside_fraction * 100;
      var pctText = pct < 0.1 ? "less than 0.1" : pct > 99.9 ? "more than 99.9" : pct.toFixed(1);
      msg = "Partly outside the study boundary: " + pctText + "% (" + formatAcres(data.inside_acres) + ") inside, " +
        formatAcres(data.outside_acres) + " outside.";
    } else {
      msg = "Entirely outside the study boundary (0 acres inside).";
    }
    els.resMessage.textContent = msg;
    els.resMessage.className = "message " + data.relation;
    els.resMessage.hidden = false;
    setSelectionSummary(formatAcres(data.full_acres) + " · " + formatAcres(data.inside_acres).replace(" acres", "") + " inside boundary", false);
  }

  els.btnDraw.addEventListener("click", startDrawing);
  els.btnReplace.addEventListener("click", startDrawing);
  els.btnClear.addEventListener("click", clearSelection);
  els.resRetry.addEventListener("click", requestArea);
  mapEl.addEventListener("pointerdown", onPointerDown);
  mapEl.addEventListener("pointermove", onPointerMove);
  mapEl.addEventListener("pointerup", onPointerUp);
  mapEl.addEventListener("pointercancel", discardDrag);
  // Capture lost without a pointerup (e.g. window lost focus mid-drag): drop the unfinished drag.
  mapEl.addEventListener("lostpointercapture", function (e) {
    if (drag && e.pointerId === drag.pointerId) discardDrag();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && drawing) {
      e.preventDefault();
      stopDrawing();
    }
  });
  updateSelectionButtons();
  setHint();

  // ---- GIS layers (Stage C): input data clipped server-side to selection ∩ study boundary ----
  var gis = (function () {
    var listEl = document.getElementById("layer-list");
    var hintEl = document.getElementById("layers-hint");
    var missingEl = document.getElementById("layers-missing");
    var vectorRenderer = L.canvas({ pane: "gisVectorPane", padding: 0.5 });
    // List order is drawing order: vectors draw above rasters, and within a group the layer
    // nearer the top of the list draws on top (as in a GIS table of contents).
    var GROUPS = [["vector", "Vectors (drawn above rasters)"], ["raster", "Rasters"]];
    var ORDER = ["drainage", "buildings", "wetlands", "floodplain", "soil", "slope", "groundwater", "ksat", "rainfall", "dem", "naip"];
    var drawOrder = [];  // ids, top of list first
    var layers = {};  // id -> { meta, el: {...}, on, seq, controller, overlay, opacity, data }

    function esc(v) {
      return String(v).replace(/[&<>"']/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
      });
    }

    function num(v) {
      var a = Math.abs(v);
      var d = a >= 100 ? 0 : a >= 10 ? 1 : a >= 1 ? 2 : 3;
      return v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
    }

    function build(data) {
      listEl.innerHTML = "";
      var byId = {};
      data.layers.forEach(function (m) { byId[m.id] = m; });
      var ordered = ORDER.filter(function (id) { return byId[id]; })
        .concat(data.layers.map(function (m) { return m.id; }).filter(function (id) { return ORDER.indexOf(id) < 0; }));
      GROUPS.forEach(function (g) {
        var ids = ordered.filter(function (id) { return byId[id].group === g[0]; });
        if (!ids.length) return;
        var head = document.createElement("div");
        head.className = "layer-group";
        head.textContent = g[1];
        listEl.appendChild(head);
        ids.forEach(function (id) { listEl.appendChild(buildRow(byId[id])); drawOrder.push(id); });
      });
      var unavailable = data.layers.filter(function (m) { return !m.available; }).map(function (m) { return m.name + " (" + m.file + ")"; });
      var missing = (data.not_prepared || []).concat(unavailable);
      if (missing.length) {
        missingEl.textContent = "Not in Inputs: " + missing.join("; ") + ".";
        missingEl.hidden = false;
      }
      refreshEnabled();
    }

    function buildRow(meta) {
      var wrap = document.createElement("div");
      wrap.className = "layer";
      wrap.dataset.layer = meta.id;
      wrap.innerHTML =
        '<label class="layer-row"><input type="checkbox" autocomplete="off"><span class="layer-name"></span></label>' +
        '<div class="layer-body" hidden>' +
        '  <div class="layer-status" hidden><span class="spinner" aria-hidden="true"></span><span>Loading for the selected area…</span></div>' +
        '  <div class="layer-error" role="alert" hidden><span class="layer-error-text"></span> <button type="button" class="btn small">Retry</button></div>' +
        '  <div class="layer-content"></div>' +
        '  <label class="opacity-row">Opacity <input type="range" min="0" max="100" step="5" value="100" autocomplete="off"><output>100%</output></label>' +
        "</div>";
      var st = {
        meta: meta, on: false, seq: 0, controller: null, overlay: null, opacity: 1, data: null,
        el: {
          box: wrap.querySelector("input[type=checkbox]"), body: wrap.querySelector(".layer-body"),
          status: wrap.querySelector(".layer-status"), error: wrap.querySelector(".layer-error"),
          errorText: wrap.querySelector(".layer-error-text"), retry: wrap.querySelector(".layer-error button"),
          content: wrap.querySelector(".layer-content"), opacity: wrap.querySelector("input[type=range]"),
          opacityOut: wrap.querySelector("output")
        }
      };
      wrap.querySelector(".layer-name").textContent = meta.name;
      st.el.box.checked = false;  // all layers start off (also defeats Safari form restoration)
      if (!meta.available) {
        st.el.box.disabled = true;
        wrap.querySelector(".layer-row").title = meta.file + " was not found in the input folder";
      }
      st.el.box.addEventListener("change", function () { st.el.box.checked ? enable(st) : disable(st); });
      st.el.retry.addEventListener("click", function () { load(st); });
      st.el.opacity.addEventListener("input", function () {
        st.opacity = Number(st.el.opacity.value) / 100;
        st.el.opacityOut.textContent = st.el.opacity.value + "%";
        applyOpacity(st);
      });
      layers[meta.id] = st;
      return wrap;
    }

    function refreshEnabled() {
      Object.keys(layers).forEach(function (id) {
        var st = layers[id];
        st.el.box.disabled = !st.meta.available || !selection;
      });
      hintEl.textContent = selection
        ? "Input data clipped to the selection and study boundary."
        : "Draw a rectangle first to show input data.";
    }

    function enable(st) {
      if (!selection) { st.el.box.checked = false; return; }
      st.on = true;
      st.el.body.hidden = false;
      load(st);
    }

    function disable(st) {
      st.on = false;
      cancel(st);
      removeOverlay(st);
      st.el.body.hidden = true;
      st.el.box.checked = false;
    }

    function cancel(st) {
      st.seq += 1;
      if (st.controller) st.controller.abort();
      st.controller = null;
    }

    function removeOverlay(st) {
      if (st.overlay) map.removeLayer(st.overlay);
      st.overlay = null;
      st.data = null;
      updateSelectionFill();
    }

    function anyOverlay() {
      return Object.keys(layers).some(function (id) { return !!layers[id].overlay; });
    }

    function showState(st, which, text) {
      st.el.status.hidden = which !== "loading";
      st.el.error.hidden = which !== "error";
      if (which === "error") st.el.errorText.textContent = text;
      if (which !== "ready") st.el.content.innerHTML = "";
    }

    function load(st) {
      if (!selection || !st.on) return;
      cancel(st);
      removeOverlay(st);
      showState(st, "loading");
      var seq = st.seq, version = selectionVersion, b = selection.bounds;
      var controller = "AbortController" in window ? new AbortController() : null;
      st.controller = controller;
      fetch("api/layers/" + encodeURIComponent(st.meta.id) + "/aoi", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() }),
        signal: controller ? controller.signal : undefined
      })
        .catch(serverUnreachable)
        .then(readJson)
        .then(function (data) {
          if (seq !== st.seq || version !== selectionVersion || !st.on) return;  // outdated
          st.controller = null;
          render(st, data);
        })
        .catch(function (err) {
          if (seq !== st.seq || (err && err.name === "AbortError")) return;
          st.controller = null;
          showState(st, "error", err && err.message ? err.message : String(err));
        });
    }

    function render(st, data) {
      st.data = data;
      if (data.type === "image") {
        st.overlay = L.imageOverlay(data.image, data.bounds, {
          pane: st.meta.group === "raster" ? "gisRasterPane" : "gisVectorPane",
          interactive: false, opacity: st.opacity, className: "gis-image"
        }).addTo(map);
      } else if (data.type === "geojson") {
        st.overlay = L.geoJSON(data.geojson, {
          pane: "gisVectorPane",
          renderer: vectorRenderer,
          style: function (f) { return vectorStyle(st, f); },
          onEachFeature: function (f, lyr) {
            lyr.on("click", function (e) {
              if (drawing || Date.now() < suppressClicksUntil) return;
              L.popup({ maxWidth: 320 }).setLatLng(e.latlng).setContent(popupHtml(st, f)).openOn(map);
            });
          }
        }).addTo(map);
      }
      showState(st, "ready");
      st.el.content.innerHTML = describe(st, data);
      applyDrawOrder();
      updateSelectionFill();
    }

    // Enforce list order on the map regardless of which layer finished loading last.
    function applyDrawOrder() {
      var n = drawOrder.length;
      drawOrder.forEach(function (id, i) {
        var st = layers[id];
        if (st && st.overlay && st.overlay.setZIndex) st.overlay.setZIndex(n - i);
      });
      drawOrder.slice().reverse().forEach(function (id) {
        var st = layers[id];
        if (st && st.overlay && !st.overlay.setZIndex && st.overlay.bringToFront) st.overlay.bringToFront();
      });
    }

    function vectorStyle(st, f) {
      var color = (f.properties && f.properties._color) || "#888";
      var s = (st.data && st.data.style) || {};
      return {
        color: color, weight: s.weight || 2, opacity: 0.95 * st.opacity,
        fillColor: color, fillOpacity: (s.fillOpacity != null ? s.fillOpacity : 0.32) * st.opacity
      };
    }

    function applyOpacity(st) {
      if (!st.overlay) return;
      if (st.overlay.setOpacity) st.overlay.setOpacity(st.opacity);
      else st.overlay.setStyle(function (f) { return vectorStyle(st, f); });
    }

    function popupHtml(st, f) {
      var fields = (st.data && st.data.fields) || {};
      var props = f.properties || {};
      var rows = Object.keys(fields).filter(function (k) { return props[k] !== undefined && props[k] !== null && props[k] !== ""; })
        .map(function (k) { return "<tr><th>" + esc(fields[k]) + "</th><td>" + esc(props[k]) + "</td></tr>"; });
      return '<div class="popup-title">' + esc(st.meta.name) + "</div>" +
        (rows.length ? '<table class="popup-table">' + rows.join("") + "</table>" : "<em>No attributes</em>");
    }

    // Always visible: warnings, legend (and the opacity slider below). Everything else in Details.
    function describe(st, d) {
      var h = [], more = [];
      if (d.message) h.push('<div class="layer-msg">' + esc(d.message) + "</div>");
      if (d.coverage && d.coverage.valid_fraction < 0.995 && d.type !== "empty") {
        h.push('<div class="layer-msg">Data covers ' + (d.coverage.valid_fraction * 100).toFixed(0) +
          "% of the selected area; the rest has no values.</div>");
      }
      var lg = d.legend;
      if (lg && lg.kind === "gradient") {
        h.push('<div class="gradient" style="background:linear-gradient(to right,' + lg.gradient.map(esc).join(",") + ')"></div>' +
          '<div class="gradient-labels"><span>' + num(lg.min) + "</span><span>" + num(lg.max) + " " + esc(lg.units || "") + "</span></div>");
        more.push(esc(lg.note) + ".");
      } else if (lg && lg.kind === "categories" && (lg.items.length > 1 || st.meta.kind === "soil")) {
        h.push('<div class="cats">' + lg.items.map(function (it) {
          return '<span class="cat"><i style="background:' + esc(it[0]) + '"></i>' + esc(it[1]) + "</span>";
        }).join("") + "</div>");
      } else if (lg && lg.kind === "categories") {
        h.push('<div class="cats"><span class="cat"><i style="background:' + esc(lg.items[0][0]) + '"></i>' +
          (d.type === "geojson" ? d.feature_count.toLocaleString("en-US") + " feature" + (d.feature_count === 1 ? "" : "s") + "; click for attributes" : esc(lg.items[0][1])) +
          "</span></div>");
      } else if (lg && lg.kind === "rgb") {
        more.push(esc(lg.label) + ".");
      }
      if (d.stats) {
        var u = d.units ? " " + esc(d.units) : "";
        more.push("In selection: min " + num(d.stats.min) + " · median " + num(d.stats.median) + " · mean " + num(d.stats.mean) +
          " · max " + num(d.stats.max) + u + ".");
      }
      if (d.feature_count != null && d.type === "geojson" && st.meta.kind === "soil") {
        more.push(d.feature_count.toLocaleString("en-US") + " features in selection; click one for its attributes.");
      }
      (d.notes || []).forEach(function (n) { more.push(esc(n)); });
      var src = [d.source_file];
      if (d.native_resolution_ft) src.push(d.native_resolution_ft + " ft cells");
      if (d.display_simplify_ft) src.push("outlines simplified to " + d.display_simplify_ft + " ft for display");
      more.push("Source: " + esc(src.filter(Boolean).join(", ")) + ".");
      h.push('<details class="layer-details"><summary>Details</summary>' + more.map(function (m) {
        return '<div class="layer-note">' + m + "</div>";
      }).join("") + "</details>");
      return h.join("");
    }

    function onSelectionChanged() {
      refreshEnabled();
      Object.keys(layers).forEach(function (id) { if (layers[id].on) load(layers[id]); });
    }

    function onSelectionCleared() {
      Object.keys(layers).forEach(function (id) { disable(layers[id]); });
      map.closePopup();
      refreshEnabled();
    }

    fetch("api/layers", { headers: { Accept: "application/json" } })
      .catch(serverUnreachable)
      .then(readJson)
      .then(build)
      .catch(function (err) {
        listEl.innerHTML = '<p class="layer-error"></p>';
        listEl.firstChild.textContent = "Could not load the layer list: " + (err && err.message ? err.message : String(err));
      });

    return {
      onSelectionChanged: onSelectionChanged,
      onSelectionCleared: onSelectionCleared,
      anyOverlay: anyOverlay,
      state: function () {
        var out = {};
        Object.keys(layers).forEach(function (id) {
          var st = layers[id];
          out[id] = { on: st.on, disabled: st.el.box.disabled, loading: !st.el.status.hidden, error: st.el.error.hidden ? null : st.el.errorText.textContent,
            type: st.data && st.data.type, hasOverlay: !!(st.overlay && map.hasLayer(st.overlay)), opacity: st.opacity,
            bounds: st.data && st.data.bounds };
        });
        return out;
      }
    };
  })();

  // ---- Sizing: keep Leaflet in sync with its container (initial layout, window and sidebar resizes) ----
  if ("ResizeObserver" in window) {
    new ResizeObserver(function () { map.invalidateSize({ debounceMoveend: true }); applyPendingFrame(); }).observe(mapEl);
  } else {
    window.addEventListener("resize", function () { map.invalidateSize(); applyPendingFrame(); });
  }
  window.addEventListener("load", function () { map.invalidateSize(); applyPendingFrame(); });

  loadBoundary();

  // Session id for run ownership (backend/runs.py): random, created for each page load and kept only in memory,
  // so duplicated tabs and tabs opened from this one always get their own id (nothing is copied via storage).
  // It isolates this page's runs from other pages; it is not a login. Sent only on run and cancel requests.
  function randomUuid() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    var b = new Uint8Array(16);
    window.crypto.getRandomValues(b);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    var h = Array.prototype.map.call(b, function (x) { return (x + 256).toString(16).slice(1); }).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }
  var sessionId = randomUuid();
  function apiHeaders(extra) {
    return Object.assign({ "Content-Type": "application/json", Accept: "application/json", "X-GI-Session": sessionId },
                         extra || {});
  }

  // Handle for debugging in the browser console.
  window.giPlace = {
    newRunToken: randomUuid,
    apiHeaders: apiHeaders,
    map: map,
    basemaps: basemaps,
    zoomToStudyArea: zoomToStudyArea,
    getSelection: function () { return selection && selection.bounds; },
    getSelectionVersion: function () { return selectionVersion; },
    formatAcres: formatAcres,
    setExtraOverlayCheck: function (fn) { extraOverlayChecks.push(fn); updateSelectionFill(); },
    updateSelectionFill: updateSelectionFill,
    serverUnreachable: serverUnreachable,
    readJson: readJson,
    gis: gis
  };
})();
