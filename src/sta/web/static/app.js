/* STA paper desk: theme state and motion orchestration.
   Motion (motion.dev) drives observation and sequencing; the keyframes live in
   app.css so a stylesheet failure can never leave an element invisible.
   Every motion here answers one question: "what just changed?" */

(function () {
  "use strict";

  var root = document.documentElement;
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var M = window.Motion;

  /* ------------------------------------------------------------- theme */

  function labelFor(theme) {
    return theme === "night" ? "Paper" : "Night";
  }

  function applyTheme(theme) {
    root.setAttribute("data-theme", theme);
    var button = document.querySelector("[data-theme-toggle]");
    if (button) {
      button.textContent = labelFor(theme);
      button.setAttribute(
        "aria-label",
        theme === "night" ? "Switch to the paper theme" : "Switch to the night theme");
    }
    document.dispatchEvent(new CustomEvent("sta:theme", { detail: { theme: theme } }));
  }

  function initTheme() {
    var button = document.querySelector("[data-theme-toggle]");
    applyTheme(root.getAttribute("data-theme") || "paper");
    if (!button) return;
    button.addEventListener("click", function () {
      var next = root.getAttribute("data-theme") === "night" ? "paper" : "night";
      try { localStorage.setItem("sta.theme", next); } catch (err) { /* private mode */ }
      applyTheme(next);
      if (!reduced && M) {
        M.animate(root, { opacity: [0.72, 1] }, { duration: 0.12, ease: [0.2, 0, 0, 1] });
      }
    });
  }

  /* ------------------------------------------------- viewport-triggered */

  /* The stop line draws when its band scrolls into view, once. Drawing five
     off-screen ratchets on load is wasted work and reads as a slideshow. */
  function initDraw() {
    if (reduced || !M) return;
    M.inView("[data-draw]", function (el) {
      el.setAttribute("data-drawn", "");
      return function () { el.removeAttribute("data-drawn"); };
    }, { amount: 0.25 });
  }

  /* The coverage meter fills when it scrolls into view, once. */
  function initMeter() {
    if (reduced || !M) return;
    M.inView("[data-meter]", function (el) {
      el.setAttribute("data-metered", "");
      return function () { el.removeAttribute("data-metered"); };
    }, { amount: 0.25 });
  }

  /* -------------------------------------------------------- HTMX swaps */

  /* Track/Skip returns a replacement row. The state text is the only thing
     that changed, so only the state text animates. */
  function initSwaps() {
    if (reduced || !M) return;
    document.body.addEventListener("htmx:afterSwap", function (event) {
      var row = event.target.closest ? event.target.closest("tr") : null;
      if (!row) return;
      var state = row.querySelector(".state");
      if (!state) return;
      M.animate(state, { opacity: [0, 1], y: [4, 0] },
                { duration: 0.18, ease: [0.2, 0, 0, 1] });
    });
  }

  function start() {
    initTheme();
    initDraw();
    initMeter();
    initSwaps();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
