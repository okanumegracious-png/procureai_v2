/* ProcureAI theme controller. Logo artwork follows the visible surface. */
(function () {
  "use strict";

  var STORAGE_KEY = "procureai-theme";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  var logoUpdateQueued = false;

  function storedPreference() {
    try {
      var value = window.localStorage.getItem(STORAGE_KEY);
      return value === "dark" || value === "light" ? value : null;
    } catch (error) { return null; }
  }
  function systemTheme() { return media && media.matches ? "dark" : "light"; }
  function resolvedTheme() { return storedPreference() || systemTheme(); }

  function colorIsDark(color) {
    if (!color || color === "transparent") return null;
    var match = color.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!match || (match[4] !== undefined && Number(match[4]) === 0)) return null;
    var channels = [Number(match[1]), Number(match[2]), Number(match[3])].map(function (value) {
      value /= 255;
      return value <= 0.04045 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4);
    });
    return (0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]) < 0.22;
  }

  function darkSurfaceFor(element) {
    var forced = element.getAttribute("data-logo-surface");
    if (forced === "dark") return true;
    if (forced === "light") return false;

    // The login card is a known theme-controlled surface. Use the active
    // theme directly instead of inferring its colour from computed styles.
    // This keeps the logo in sync even while the card is animating between
    // light and dark backgrounds.
    if (element.closest && element.closest(".login-card")) {
      return root.getAttribute("data-theme") === "dark";
    }

    var node = element.parentElement;
    while (node && node !== document.documentElement) {
      var style = window.getComputedStyle(node);
      var imageColors = (style.backgroundImage || "").match(/rgba?\([^)]*\)/gi);
      if (imageColors && imageColors.length) {
        var darkVotes = 0, knownVotes = 0;
        imageColors.forEach(function (color) {
          var result = colorIsDark(color);
          if (result !== null) { knownVotes += 1; if (result) darkVotes += 1; }
        });
        if (knownVotes) return darkVotes / knownVotes >= 0.5;
      }
      var backgroundDark = colorIsDark(style.backgroundColor);
      if (backgroundDark !== null) return backgroundDark;
      node = node.parentElement;
    }
    return colorIsDark(window.getComputedStyle(document.body).backgroundColor) === true;
  }

  function updateLogos() {
    var logos = document.querySelectorAll("img[data-logo-light][data-logo-dark]");
    for (var index = 0; index < logos.length; index += 1) {
      var logo = logos[index];
      // Ignore logos inside hidden screens. They are recalculated when shown.
      if (!logo.getClientRects().length) continue;
      var next = darkSurfaceFor(logo) ? logo.getAttribute("data-logo-dark") : logo.getAttribute("data-logo-light");
      if (next && logo.getAttribute("src") !== next) logo.setAttribute("src", next);
    }
  }

  function queueLogoUpdate() {
    if (logoUpdateQueued) return;
    logoUpdateQueued = true;
    window.requestAnimationFrame(function () {
      logoUpdateQueued = false;
      updateLogos();
    });
  }

  function updateControls(theme) {
    var dark = theme === "dark";
    var label = dark ? "Switch to light mode" : "Switch to dark mode";
    document.querySelectorAll(".theme-toggle").forEach(function (button) {
      button.setAttribute("aria-pressed", dark ? "true" : "false");
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
    });
    var favicon = document.querySelector('link[rel="icon"][data-logo-light][data-logo-dark]');
    if (favicon) {
      var nextFavicon = dark ? favicon.getAttribute("data-logo-dark") : favicon.getAttribute("data-logo-light");
      if (nextFavicon) favicon.setAttribute("href", nextFavicon);
    }
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0e1622" : "#101b2d");
    queueLogoUpdate();
  }

  function applyTheme(theme, persist) {
    root.setAttribute("data-theme", theme);
    root.style.colorScheme = theme;
    if (persist) {
      try { window.localStorage.setItem(STORAGE_KEY, theme); }
      catch (error) { /* The visual change still applies if storage is unavailable. */ }
    }
    updateControls(theme);
  }

  function toggleTheme() {
    applyTheme(resolvedTheme() === "dark" ? "light" : "dark", true);
  }

  applyTheme(resolvedTheme(), false);

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    var button = target.closest(".theme-toggle");
    if (!button) return;
    event.preventDefault();
    toggleTheme();
  });

  // Re-evaluate logos when login/onboarding/workspace visibility changes.
  if (window.MutationObserver && document.body) {
    var visibilityObserver = new MutationObserver(queueLogoUpdate);
    visibilityObserver.observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ["hidden", "class"]
    });
  }

  if (media) {
    var onSystemChange = function () {
      if (!storedPreference()) applyTheme(systemTheme(), false);
    };
    if (media.addEventListener) media.addEventListener("change", onSystemChange);
    else if (media.addListener) media.addListener(onSystemChange);
  }

  window.addEventListener("storage", function (event) {
    if (event.key === STORAGE_KEY) applyTheme(resolvedTheme(), false);
  });
})();