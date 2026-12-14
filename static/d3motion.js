/* D3 Motion Pro: lightweight spring-physics press feedback.
   Semi-implicit Euler integration is frame-rate independent and only runs
   while an element is moving. No timers, layout reads, or continuous loops. */
(() => {
  "use strict";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const pressable = "button:not(:disabled), .nav-item, [data-metric-page], .action-btn";
  const active = new WeakMap();
  const pressed = new Set();
  const stiffness = 620;
  const damping = 36;
  const restSpeed = 0.0015;
  const restDistance = 0.0008;

  function animateScale(element, target) {
    if (reduceMotion.matches) {
      element.style.scale = "";
      return;
    }
    let state = active.get(element);
    if (!state) state = { value: Number.parseFloat(element.style.scale) || 1, velocity: 0, target, frame: 0, last: 0 };
    state.target = target;
    if (!state.frame) {
      state.last = 0;
      state.frame = requestAnimationFrame(function tick(now) {
        if (!state.last) state.last = now;
        const dt = Math.min((now - state.last) / 1000, 1 / 30);
        state.last = now;
        const acceleration = -stiffness * (state.value - state.target) - damping * state.velocity;
        state.velocity += acceleration * dt;
        state.value += state.velocity * dt;
        element.style.scale = state.value.toFixed(4);
        if (Math.abs(state.velocity) < restSpeed && Math.abs(state.value - state.target) < restDistance) {
          if (state.target === 1) element.style.scale = "";
          else element.style.scale = state.target.toFixed(4);
          state.frame = 0;
          state.value = state.target;
          state.velocity = 0;
          active.delete(element);
          return;
        }
        state.frame = requestAnimationFrame(tick);
      });
    }
    active.set(element, state);
  }

  document.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    const element = event.target.closest(pressable);
    if (!element) return;
    pressed.add(element);
    animateScale(element, 0.985);
  }, { passive: true });

  function release(event) {
    const element = event.target?.closest?.(pressable);
    if (element) pressed.add(element);
    pressed.forEach(node => animateScale(node, 1));
    pressed.clear();
  }
  document.addEventListener("pointerup", release, true);
  document.addEventListener("pointercancel", release, true);
  document.addEventListener("click", event => {
    const element = event.target.closest(pressable);
    if (element) animateScale(element, 1);
  }, true);
  reduceMotion.addEventListener?.("change", event => {
    if (event.matches) document.querySelectorAll("[style*='scale']").forEach(node => { node.style.scale = ""; });
  });
})();
