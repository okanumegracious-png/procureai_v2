/* ProcureAI theme controller: system-aware dark mode with a manual override. */
(function () {
  "use strict";

  var STORAGE_KEY = "procureai-theme";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function storedPreference() {
    try {
      var value = window.localStorage.getItem(STORAGE_KEY);
      return value === "dark" || value === "light" ? value : null;
    } catch (error) {
      return null;
    }
  }

  function systemTheme() {
    return media && media.matches ? "dark" : "light";
  }

  function resolvedTheme() {
    return storedPreference() || systemTheme();
  }

  function updateControls(theme) {
    var dark = theme === "dark";
    var label = dark ? "Switch to light mode" : "Switch to dark mode";
    var buttons = document.querySelectorAll(".theme-toggle");

    for (var index = 0; index < buttons.length; index += 1) {
      var button = buttons[index];
      button.setAttribute("aria-pressed", dark ? "true" : "false");
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
    }

    var logos = document.querySelectorAll("img[data-logo-light][data-logo-dark]");
    for (var logoIndex = 0; logoIndex < logos.length; logoIndex += 1) {
      var logo = logos[logoIndex];
      var nextLogo = dark ? logo.getAttribute("data-logo-dark") : logo.getAttribute("data-logo-light");
      if (nextLogo && logo.getAttribute("src") !== nextLogo) logo.setAttribute("src", nextLogo);
    }

    var favicon = document.querySelector('link[rel="icon"][data-logo-light][data-logo-dark]');
    if (favicon) {
      var nextFavicon = dark ? favicon.getAttribute("data-logo-dark") : favicon.getAttribute("data-logo-light");
      if (nextFavicon) favicon.setAttribute("href", nextFavicon);
    }

    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", dark ? "#0e1622" : "#101b2d");
    }
  }

  function applyTheme(theme, persist) {
    root.setAttribute("data-theme", theme);
    root.style.colorScheme = theme;

    if (persist) {
      try {
        window.localStorage.setItem(STORAGE_KEY, theme);
      } catch (error) {
        /* Private browsing or storage disabled: the visual change still applies. */
      }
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

  if (media) {
    var onSystemChange = function () {
      if (!storedPreference()) applyTheme(systemTheme(), false);
    };
    if (media.addEventListener) {
      media.addEventListener("change", onSystemChange);
    } else if (media.addListener) {
      media.addListener(onSystemChange);
    }
  }

  window.addEventListener("storage", function (event) {
    if (event.key === STORAGE_KEY) applyTheme(resolvedTheme(), false);
  });
})();
