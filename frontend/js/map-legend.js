/* On-map legend for result layers (bottom right). Modules report what they currently draw:
 *   giPlace.mapLegend.set("step2", [{ label, color: "#rrggbb", alpha }], "Feasibility");
 * Groups are listed in a fixed order (feasibility above existing conditions, as drawn on the map).
 * The legend hides itself when no result layer is shown and can be collapsed. */
(function () {
  "use strict";

  var G = window.giPlace;
  if (!G) return;
  var ORDER = ["step2", "step1"];
  var groups = {};  // id -> { title, items }
  var collapsed = false;

  function esc(v) {
    return String(v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function rgba(color, alpha) {
    return "rgba(" + parseInt(color.slice(1, 3), 16) + "," + parseInt(color.slice(3, 5), 16) + "," +
      parseInt(color.slice(5, 7), 16) + "," + alpha + ")";
  }

  var Control = L.Control.extend({
    options: { position: "bottomright" },
    onAdd: function () {
      var div = L.DomUtil.create("div", "map-legend");
      div.setAttribute("role", "region");
      div.setAttribute("aria-label", "Map legend");
      L.DomEvent.disableClickPropagation(div);
      L.DomEvent.disableScrollPropagation(div);
      return div;
    }
  });
  var control = new Control();
  control.addTo(G.map);
  var box = control.getContainer();

  function render() {
    var ids = ORDER.filter(function (id) { return groups[id] && groups[id].items.length; });
    box.hidden = !ids.length;
    if (!ids.length) { box.innerHTML = ""; return; }
    var h = ['<button type="button" class="map-legend-toggle" aria-expanded="' + !collapsed + '">' +
      '<span>Legend</span><span aria-hidden="true">' + (collapsed ? "▸" : "▾") + "</span></button>"];
    if (!collapsed) {
      ids.forEach(function (id) {
        var g = groups[id];
        h.push('<div class="map-legend-group"><div class="map-legend-title">' + esc(g.title) + "</div>");
        g.items.forEach(function (it) {
          h.push('<div class="map-legend-row"><i style="background:' + rgba(it.color, it.alpha) + '"></i>' +
            "<span>" + esc(it.label) + "</span></div>");
        });
        h.push("</div>");
      });
    }
    box.innerHTML = h.join("");
    box.querySelector(".map-legend-toggle").addEventListener("click", function () {
      collapsed = !collapsed;
      render();
    });
  }

  G.mapLegend = {
    set: function (id, items, title) {
      groups[id] = { title: title || id, items: items || [] };
      render();
    }
  };
  render();
})();
