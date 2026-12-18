/* Sidebar tabs. Inactive panels are only hidden, so their controls keep all state
 * (selection, layer toggles, edited BMP values) while another tab is shown. */
(function () {
  "use strict";

  var tabs = Array.prototype.slice.call(document.querySelectorAll('.tabs [role="tab"]'));
  var panelsEl = document.querySelector(".panels");
  var scrollByTab = {};  // each tab keeps its own scroll position

  function select(tab, focus) {
    var current = tabs.filter(function (t) { return t.getAttribute("aria-selected") === "true"; })[0];
    if (current === tab) return;
    if (current) scrollByTab[current.id] = panelsEl.scrollTop;
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    panelsEl.scrollTop = scrollByTab[tab.id] || 0;
    if (focus) tab.focus();
  }

  tabs.forEach(function (tab, i) {
    tab.addEventListener("click", function () { select(tab, false); });
    tab.addEventListener("keydown", function (e) {
      var next = null;
      if (e.key === "ArrowRight") next = tabs[(i + 1) % tabs.length];
      else if (e.key === "ArrowLeft") next = tabs[(i - 1 + tabs.length) % tabs.length];
      else if (e.key === "Home") next = tabs[0];
      else if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) { e.preventDefault(); select(next, true); }
    });
  });

  window.giPlaceTabs = {
    select: function (id) { select(document.getElementById(id), false); },
    current: function () { return tabs.filter(function (t) { return t.getAttribute("aria-selected") === "true"; })[0].id; }
  };
})();
