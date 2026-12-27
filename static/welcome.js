// Landing page behaviour: magic-link signup without leaving the page,
// plus a small signed-in acknowledgement in the header.
(() => {
  "use strict";


  // One-time scroll reveals for meaningful landing-page content groups.
  const revealElements = document.querySelectorAll(".reveal");
  const reduceMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  if (reduceMotion || !("IntersectionObserver" in window)) {
    revealElements.forEach(element => element.classList.add("is-visible"));
  } else {
    revealElements.forEach(element => {
      const delay = Number.parseInt(element.dataset.delay || "0", 10);
      element.style.setProperty(
        "--reveal-delay",
        `${Number.isFinite(delay) ? Math.max(0, delay) : 0}ms`
      );
    });

    const revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach(entry => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.15 });

    revealElements.forEach(element => revealObserver.observe(element));
  }

  const setStatus = (form, message, tone) => {
    const status = form.querySelector(".form-status");
    if (!status) return;
    status.textContent = message;
    if (tone) status.dataset.tone = tone;
    else delete status.dataset.tone;
  };

  const submitSignup = async (form, event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const button = form.querySelector('button[type="submit"]');
    const data = new FormData(form);
    const label = button ? button.textContent : "";
    if (button) { button.disabled = true; button.textContent = "Sending secure link…"; }
    setStatus(form, "");

    try {
      const response = await fetch("/api/auth/magic/request", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({
          action: "register",
          email: String(data.get("email") || "").trim(),
          company_name: String(data.get("company_name") || "").trim()
        })
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || "We could not send your sign-up link. Please try again.");
      setStatus(form, payload.message || "Check your inbox for the one-time link that creates your workspace.", "ok");
      form.reset();
    } catch (error) {
      setStatus(form, error.message || "Could not send the email link.", "error");
    } finally {
      if (button) { button.disabled = false; button.textContent = label; }
    }
  };

  document.querySelectorAll("form.signup").forEach(form => {
    form.addEventListener("submit", event => submitSignup(form, event));
  });

  const headCta = document.getElementById("headCta");
  if (headCta && window.fetch) {
    fetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" })
      .then(response => response.ok ? response.json() : null)
      .then(session => {
        if (session && session.authenticated) {
          headCta.href = "/";
          headCta.textContent = "Open workspace";
        }
      })
      .catch(() => { /* the landing page works signed out */ });
  }

  // Split the oversized wordmark into independently animated, accessible letters.
  const footerWordmark = document.querySelector(".foot-wordmark");
  if (footerWordmark) {
    const label = footerWordmark.textContent.trim();
    footerWordmark.setAttribute("aria-label", label);
    footerWordmark.innerHTML = Array.from(label).map((letter, index) =>
      '<span class="letter" aria-hidden="true" style="--letter-index:' + index + '">' +
      (letter === " " ? "&nbsp;" : letter) + '</span>'
    ).join("") + '<span aria-hidden="true">®</span>';
  }
})();
