/* ProcureAI theme controller: logo contrast follows its rendered surface, not the selected theme. */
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
    function colorIsDark(color) {
      var match = color && color.match(/rgba?\\((\\d+)\\s*,\\s*(\\d+)\\s*,\\s*(\\d+)(?:\\s*,\\s*([\\d.]+))?\\)/i);
      if (!match || (match[4] !== undefined && Number(match[4]) === 0)) return null;
      var channels = [Number(match[1]), Number(match[2]), Number(match[3])].map(function (value) {
        value /= 255;
        return value <= 0.04045 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4);
      });
      return (0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]) < 0.22;
    }
    function darkSurfaceFor(element) {
      var node = element.parentElement;
      while (node && node !== document.documentElement) {
        var style = window.getComputedStyle(node);
        var imageColors = (style.backgroundImage || "").match(/rgba?\\([^)]*\\)/gi);
        if (imageColors && imageColors.length) {
          var darkVotes = 0;
          var knownVotes = 0;
          for (var colorIndex = 0; colorIndex < imageColors.length; colorIndex += 1) {
            var imageDark = colorIsDark(imageColors[colorIndex]);
            if (imageDark !== null) { knownVotes += 1; if (imageDark) darkVotes += 1; }
          }
          if (knownVotes) return darkVotes / knownVotes >= 0.5;
        }
        var backgroundDark = colorIsDark(style.backgroundColor);
        if (backgroundDark !== null) return backgroundDark;
        node = node.parentElement;
      }
      return colorIsDark(window.getComputedStyle(document.body).backgroundColor) === true;
    }
    for (var logoIndex = 0; logoIndex < logos.length; logoIndex += 1) {
      var logo = logos[logoIndex];
      var nextLogo = darkSurfaceFor(logo) ? logo.getAttribute("data-logo-dark") : logo.getAttribute("data-logo-light");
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
