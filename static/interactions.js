/* ProcureAI workspace interaction layer
 * Progressive enhancement only: existing API handlers and workflow rules remain authoritative.
 */
(() => {
  "use strict";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const supportsFinePointer = window.matchMedia("(hover: hover) and (pointer: fine)");

  // Page changes feel intentional without delaying navigation or data loading.
  document.addEventListener("click", event => {
    const nav = event.target.closest(".nav-item[data-page]");
    if (nav) {
      // Avoid forced synchronous layout and page-transition work in Android's
      // standalone PWA, where the navigation shell should remain immediate.
      if (window.matchMedia("(max-width: 800px)").matches || reduceMotion.matches) return;
      const page = document.getElementById("page-" + nav.dataset.page);
      if (page) {
        page.classList.remove("page-enter");
        requestAnimationFrame(() => page.classList.add("page-enter"));
      }
    }
  });

  // Make clickable dashboard cards keyboard-operable as well as pointer-operable.
  document.querySelectorAll("[data-metric-page]").forEach(card => {
    if (card.matches("button,a,input,select,textarea")) return;
    card.setAttribute("role", "button");
    if (!card.hasAttribute("tabindex")) card.tabIndex = 0;
    if (!card.hasAttribute("aria-label")) {
      const label = card.querySelector(".metric-top, h2, h3, strong");
      if (label) card.setAttribute("aria-label", label.textContent.trim());
    }
    card.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      card.click();
    });
  });

  // Consistent tactile feedback across buttons and interactive surfaces.
  const pressable = "button:not(:disabled), .nav-item, [data-metric-page], .action-btn";
  document.addEventListener("pointerdown", event => {
    const target = event.target.closest(pressable);
    if (target) target.classList.add("interaction-pressed");
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(type => {
    document.addEventListener(type, event => {
      const target = event.target.closest?.(pressable);
      if (target) target.classList.remove("interaction-pressed");
      if (type !== "pointerleave") {
        document.querySelectorAll(".interaction-pressed").forEach(node => node.classList.remove("interaction-pressed"));
      }
    }, true);
  });

  // Clear, visible validation state; native browser validation remains in charge.
  document.addEventListener("invalid", event => {
    const field = event.target;
    const label = field.closest("label");
    if (label) label.classList.add("field-invalid");
  }, true);
  document.addEventListener("input", event => {
    const field = event.target;
    if (field.matches("input,select,textarea") && (field.checkValidity() || !field.required)) {
      field.closest("label")?.classList.remove("field-invalid");
    }
  });
  document.addEventListener("change", event => {
    const field = event.target;
    if (field.matches('input[type="checkbox"], input[type="radio"]')) {
      const label = field.closest("label");
      if (label) label.classList.toggle("choice-selected", field.checked);
    }
  });
  document.querySelectorAll('input[type="checkbox"]:checked,input[type="radio"]:checked').forEach(field => {
    field.closest("label")?.classList.add("choice-selected");
  });

  // Dialog transitions follow the existing .open contract and focus-management code.
  // Only touch the class when it is out of sync. Calling classList.add() with a
  // token that is already present still rewrites the class attribute, which
  // re-triggers this observer and freezes the page in an endless microtask loop.
  const syncDialogVisibility = backdrop => {
    if (!backdrop?.classList?.contains("modal-backdrop")) return;
    const visible = backdrop.classList.contains("open");
    if (backdrop.classList.contains("interaction-visible") === visible) return;
    backdrop.classList.toggle("interaction-visible", visible);
  };
  const dialogObserver = new MutationObserver(records => {
    for (const record of records) syncDialogVisibility(record.target);
  });
  document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
    dialogObserver.observe(backdrop, { attributes: true, attributeFilter: ["class"] });
    syncDialogVisibility(backdrop);
  });

  // Prevent stale animation classes when the browser restores a page from bfcache.
  window.addEventListener("pageshow", () => {
    document.querySelectorAll(".interaction-pressed").forEach(node => node.classList.remove("interaction-pressed"));
  });
  if (reduceMotion.matches) document.documentElement.classList.add("reduced-motion");
  reduceMotion.addEventListener?.("change", event => {
    document.documentElement.classList.toggle("reduced-motion", event.matches);
  });
  // Fine-pointer-only hover treatments should not create sticky hover states on touch.
  document.documentElement.classList.toggle("fine-pointer", supportsFinePointer.matches);
})();
