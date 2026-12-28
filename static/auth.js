// Authentication and workspace gateway. The dashboard remains hidden until a user chooses a workspace.
(() => {
  const loginScreen = document.getElementById("loginScreen");
  const onboardingScreen = document.getElementById("onboardingScreen");
  const appShell = document.getElementById("appShell");
  const loginError = document.getElementById("loginError");
  const loginForm = document.getElementById("loginForm");
  const loginButton = loginForm?.querySelector('button[type="submit"]');
  const registerForm = document.getElementById("registerForm");
  const loginSwitch = document.getElementById("loginSwitch");
  const showRegisterBtn = document.getElementById("showRegisterBtn");
  const backToLoginBtn = document.getElementById("backToLoginBtn");
  const initialParams = new URLSearchParams(window.location.search);
  const signInIntent = initialParams.has("signin") || initialParams.get("demo") === "1";
  let currentSession = null;

  const showRegisterPanel = show => {
    document.querySelectorAll(".login-card:not(.login-register-card)").forEach(card => { card.hidden = show; });
    if (registerForm) registerForm.hidden = !show;
    if (loginSwitch) loginSwitch.hidden = show;
    if (loginError) loginError.textContent = "";
    window.scrollTo(0, 0);
    if (show) registerForm?.querySelector('input[name="company_name"]')?.focus();
  };

  const showLogin = message => {
    if (loginScreen) loginScreen.hidden = false;
    if (onboardingScreen) onboardingScreen.hidden = true;
    if (appShell) appShell.hidden = true;
    showRegisterPanel(false);
    if (loginError) loginError.textContent = message || "";
  };
  const showOnboarding = session => {
    if (loginScreen) loginScreen.hidden = true;
    if (onboardingScreen) onboardingScreen.hidden = false;
    if (appShell) appShell.hidden = true;
    window.scrollTo(0, 0);
    const companyName = String(session?.company_name || "").trim();
    const registrationNumber = String(session?.registration_number || "").trim();
    const nameNode = document.getElementById("workspaceCompanyName");
    const registrationNode = document.getElementById("workspaceRegistrationNumber");
    const adminCreateSection = document.getElementById("adminCreateWorkspaceSection");
    if (nameNode) nameNode.textContent = companyName || "Your company workspace";
    if (registrationNode) {
      registrationNode.textContent = registrationNumber ? `RC / Registration No.: ${registrationNumber}` : "";
      registrationNode.hidden = !registrationNumber;
    }
    // Only the authenticated platform administrator (the default tenant login)
    // can see the control for creating another company workspace.
    if (adminCreateSection) adminCreateSection.hidden = session?.tenant_id !== "default";
  };
  const showWorkspace = () => {
    if (loginScreen) loginScreen.hidden = true;
    if (onboardingScreen) onboardingScreen.hidden = true;
    if (appShell) appShell.hidden = false;
    window.scrollTo(0, 0);
  };
  const onboardingSeenKey = () => "procureai:onboarding-seen:" + (currentSession?.tenant_id || "default");
  // The landing page is the public front door: signed-out visitors without an
  // explicit sign-in intent are sent there instead of seeing the login screen.
  const handleSignedOut = () => {
    if (!signInIntent) { window.location.replace("/welcome"); return false; }
    showLogin();
    return false;
  };
  const loadWorkspace = async () => {
    const response = await fetch("/api/auth/me", {credentials:"same-origin",cache:"no-store"});
    if (!response.ok) { return handleSignedOut(); }
    const session = await response.json();
    if (!session?.authenticated) { return handleSignedOut(); }
    currentSession = session;
    let seen = false;
    try { seen = window.localStorage.getItem(onboardingSeenKey()) === "1"; } catch (error) { seen = false; }
    if (seen) { await enterWorkspace(); return true; }
    showOnboarding(session);
    return true;
  };
  const enterWorkspace = async () => {
    try { window.localStorage.setItem(onboardingSeenKey(), "1"); } catch (error) { /* storage may be unavailable */ }
    showWorkspace();
    try {
      // Start independent startup requests together to remove a full network round-trip.
      const startupTasks = [];
      if (typeof loadCompanyProfile === "function") startupTasks.push(loadCompanyProfile());
      if (typeof fetchDashboard === "function") startupTasks.push(fetchDashboard());
      await Promise.all(startupTasks);
      window.dispatchEvent(new CustomEvent("procureai:workspace-ready", {detail: {tenantId: currentSession?.tenant_id || "default", userId: currentSession?.user_id || currentSession?.id || currentSession?.email || currentSession?.username || "member"}}));
      // Warm slower sections in the background so navigation does not wait on the network.
      if (typeof prefetchWorkspaceViews === "function") prefetchWorkspaceViews();
      // Backups are loaded only when the user opens Settings, not on every workspace entry.
    } catch (error) {
      console.error("Workspace data could not be loaded:", error);
      if (typeof showToast === "function") showToast("Workspace opened, but some data could not be loaded. Refresh and try again.", true);
    }
  };
  window.procureaiShowLogin = showLogin;
  document.getElementById("enterWorkspaceBtn")?.addEventListener("click", enterWorkspace);
  document.getElementById("topEnterWorkspaceBtn")?.addEventListener("click", enterWorkspace);
  document.getElementById("workspaceHomeBtn")?.addEventListener("click", () => {
    if (currentSession) showOnboarding(currentSession);
  });

  loginForm?.addEventListener("submit", async event => {
    event.preventDefault();
    if (loginButton) { loginButton.disabled = true; loginButton.textContent = "Signing in…"; }
    if (loginError) loginError.textContent = "";
    try {
      const response = await fetch("/api/auth/login", {
        method:"POST", credentials:"same-origin", cache:"no-store",
        headers:{"Content-Type":"application/json","Accept":"application/json"},
        body:JSON.stringify({
          username:document.getElementById("loginUsername").value.trim(),
          password:document.getElementById("loginPassword").value
        })
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Unable to sign in. Check your details and try again.");
      document.getElementById("loginPassword").value = "";
      if (!await loadWorkspace()) throw new Error("Your sign-in was accepted, but the session could not be restored.");
    } catch (error) {
      showLogin(error.message || "Sign-in failed. Please try again.");
    } finally {
      if (loginButton) { loginButton.disabled = false; loginButton.textContent = "Sign in securely"; }
    }
  });

  const submitMagicRequest = async (form, action, statusId, buttonLabel) => {
    const status = document.getElementById(statusId);
    const button = form.querySelector('button[type="submit"]');
    let nextButtonLabel = buttonLabel;
    if (button) { button.disabled = true; button.textContent = "Sending secure link…"; }
    if (status) status.textContent = "";
    const formData = new FormData(form);
    const payload = {
      action,
      email: String(formData.get("email") || "").trim(),
      full_name: String(formData.get("full_name") || "").trim(),
      company_name: String(formData.get("company_name") || "").trim(),
      registration_number: String(formData.get("registration_number") || "").trim(),
      industry: String(formData.get("industry") || "").trim(),
      currency: String(formData.get("currency") || "NGN")
    };
    try {
      const response = await fetch("/api/auth/magic/request", {
        method:"POST", credentials:"same-origin", cache:"no-store",
        headers:{"Content-Type":"application/json","Accept":"application/json"},
        body:JSON.stringify(payload)
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "We could not send your sign-in link. Please try again.");
      if (status) status.textContent = data.message || "If this email has access to a company workspace, a sign-in link is on its way. Check your inbox and spam folder.";
      if (action === "signin") {
        // Keep the address in place so the customer can request another link without retyping it.
        nextButtonLabel = "Resend sign-in link";
      } else {
        form.reset();
      }
    } catch (error) {
      if (status) status.textContent = error.message || "Could not send the email link.";
    } finally {
      if (button) { button.disabled = false; button.textContent = nextButtonLabel; }
    }
  };

  document.getElementById("magicLoginForm")?.addEventListener("submit", event => {
    event.preventDefault();
    submitMagicRequest(event.currentTarget, "signin", "magicLoginStatus", "Email me a sign-in link");
  });
  showRegisterBtn?.addEventListener("click", () => showRegisterPanel(true));
  backToLoginBtn?.addEventListener("click", () => showRegisterPanel(false));
  const startGoogleAuth = async intent => {
    const form = intent === "register" ? registerForm : document.getElementById("magicLoginForm");
    const values = form ? new FormData(form) : new FormData();
    const payload = {
      intent,
      email: String(values.get("email") || "").trim(),
      full_name: String(values.get("full_name") || "").trim(),
      company_name: String(values.get("company_name") || "").trim(),
      registration_number: String(values.get("registration_number") || "").trim(),
      industry: String(values.get("industry") || "").trim(),
      currency: String(values.get("currency") || "NGN")
    };
    const button = document.querySelector('[data-google-auth="' + intent + '"]');
    const original = button?.textContent || "";
    if (button) { button.disabled = true; button.textContent = "Connecting to Google…"; }
    if (loginError) loginError.textContent = "";
    const status = document.getElementById(intent === "register" ? "registerStatus" : "magicLoginStatus");
    if (status) status.textContent = "";
    try {
      const response = await fetch("/api/auth/google/start", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Content-Type":"application/json","Accept":"application/json"},
        body: JSON.stringify(payload)
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.authorization_url) throw new Error(data.detail || "Google sign-in could not be started.");
      window.location.assign(data.authorization_url);
    } catch (error) {
      if (status) status.textContent = error.message || "Google sign-in could not be started.";
      else if (loginError) loginError.textContent = error.message || "Google sign-in could not be started.";
      if (button) { button.disabled = false; button.textContent = original; }
    }
  };
  document.querySelectorAll("[data-google-auth]").forEach(button => {
    button.addEventListener("click", () => startGoogleAuth(button.dataset.googleAuth));
  });

  registerForm?.addEventListener("submit", event => {
    event.preventDefault();
    submitMagicRequest(registerForm, "register", "registerStatus", "Start 14-day trial");
  });
  document.getElementById("registerCompanyForm")?.addEventListener("submit", event => {
    event.preventDefault();
    submitMagicRequest(event.currentTarget, "register", "registerCompanyStatus", "Send verification link");
  });

  document.getElementById("onboardingLogoutBtn")?.addEventListener("click", async () => {
    try { await apiFetch("/api/auth/logout", {method:"POST"}); }
    finally { showLogin("You have signed out."); }
  });

  const verifyMagicLink = async token => {
    const response = await fetch("/api/auth/magic/verify", {
      method:"POST", credentials:"same-origin", cache:"no-store",
      headers:{"Content-Type":"application/json","Accept":"application/json"},
      body:JSON.stringify({token})
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "This sign-in link could not be verified.");
    return data;
  };

  (async () => {
    const params = new URLSearchParams(window.location.search);
    const magicToken = params.get("magic_token");
    if (magicToken) {
      window.history.replaceState({}, document.title, window.location.pathname + window.location.hash);
      try {
        await verifyMagicLink(magicToken);
        await loadWorkspace();
        return;
      } catch (error) {
        showLogin(error.message || "The sign-in link could not be verified.");
        return;
      }
    }
    try { await loadWorkspace(); }
    catch (error) { showLogin("Unable to verify your session. Check your connection and try again."); }
    const googleError = params.get("google_error");
    if (googleError && loginError) loginError.textContent = googleError;
  
  const legalLinkStyle = document.createElement("style");
  legalLinkStyle.textContent = `
    .procureai-legal-links{display:flex;gap:10px;align-items:center;font-size:12px}
    .procureai-legal-links a{display:inline-flex;align-items:center;justify-content:center;min-height:38px;padding:8px 14px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#243247;font-weight:700;text-decoration:none;transition:background .18s ease,border-color .18s ease,color .18s ease}
    .procureai-legal-links a:hover{background:#eef7f3;border-color:#12845f;color:#087b59}
    .google-auth-divider{display:flex;align-items:center;gap:12px;margin:14px 0;color:#8793a3;font-size:10px;font-weight:700;letter-spacing:1.4px}
    .google-auth-divider:before,.google-auth-divider:after{content:"";height:1px;flex:1;background:#dbe2e8}
    .btn-google{display:flex;align-items:center;justify-content:center;gap:10px;width:100%;background:#fff!important;border:1px solid #cbd5e1!important;color:#243247!important;box-shadow:0 1px 2px rgba(16,27,45,.05)}
    .btn-google:hover{background:#f7f9fb!important;border-color:#9aa9b9!important}
    .btn-google:disabled{opacity:.65;cursor:wait}
    .google-g-mark{font:700 17px Arial,sans-serif;color:#4285f4}
    .login-legal-links{justify-content:center;margin:16px auto 0}
    .workspace-legal-links{padding:12px 4px 0;border-top:1px solid #2a3a50;flex-wrap:wrap}
    .workspace-legal-links a{background:transparent;border-color:#53647b;color:#e1e8f0}
    .workspace-legal-links a:hover{background:#263a50;border-color:#9eb2c9;color:#fff}
    @media(max-width:600px){.procureai-legal-links{flex-wrap:wrap;justify-content:center}}
  `;
  document.head.appendChild(legalLinkStyle);
  // Public legal links remain available before sign-in and inside authenticated workspaces.
  const addLegalLinks = (host, className) => {
    if (!host || host.querySelector(".procureai-legal-links")) return;
    const nav = document.createElement("nav");
    nav.className = "procureai-legal-links " + className;
    nav.setAttribute("aria-label", "Legal information");
    const legal = document.createElement("a");
    legal.href = "/static/legal.html";
    legal.textContent = "Terms & Privacy";
    nav.append(legal);
    host.appendChild(nav);
  };
  // The onboarding footer already contains this link in the page markup.
  addLegalLinks(document.getElementById("loginScreen"), "login-legal-links");
  addLegalLinks(document.querySelector(".sidebar-bottom"), "workspace-legal-links");

})();
})();