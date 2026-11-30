// Authentication and workspace gateway. The dashboard remains hidden until a user chooses a workspace.
(() => {
  const loginScreen = document.getElementById("loginScreen");
  const onboardingScreen = document.getElementById("onboardingScreen");
  const appShell = document.getElementById("appShell");
  const loginError = document.getElementById("loginError");
  const loginForm = document.getElementById("loginForm");
  const loginButton = loginForm?.querySelector('button[type="submit"]');

  const showLogin = message => {
    if (loginScreen) loginScreen.hidden = false;
    if (onboardingScreen) onboardingScreen.hidden = true;
    if (appShell) appShell.hidden = true;
    if (loginError) loginError.textContent = message || "";
  };
  const showOnboarding = session => {
    if (loginScreen) loginScreen.hidden = true;
    if (onboardingScreen) onboardingScreen.hidden = false;
    if (appShell) appShell.hidden = true;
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
  };
  const loadWorkspace = async () => {
    const response = await fetch("/api/auth/me", {credentials:"same-origin",cache:"no-store"});
    if (!response.ok) { showLogin(); return false; }
    const session = await response.json();
    if (!session?.authenticated) { showLogin(); return false; }
    showOnboarding(session);
    return true;
  };
  const enterWorkspace = async () => {
    showWorkspace();
    try {
      if (typeof fetchDashboard === "function") await fetchDashboard();
      if (typeof loadCompanyProfile === "function") await loadCompanyProfile();
      if (typeof loadDatabaseBackups === "function") await loadDatabaseBackups();
    } catch (error) {
      console.error("Workspace data could not be loaded:", error);
      if (typeof showToast === "function") showToast("Workspace opened, but some data could not be loaded. Refresh and try again.", true);
    }
  };
  window.procureaiShowLogin = showLogin;
  document.getElementById("enterWorkspaceBtn")?.addEventListener("click", enterWorkspace);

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
      if (status) status.textContent = data.message || "Check your email for the one-time sign-in link.";
      form.reset();
    } catch (error) {
      if (status) status.textContent = error.message || "Could not send the email link.";
    } finally {
      if (button) { button.disabled = false; button.textContent = buttonLabel; }
    }
  };

  document.getElementById("magicLoginForm")?.addEventListener("submit", event => {
    event.preventDefault();
    submitMagicRequest(event.currentTarget, "signin", "magicLoginStatus", "Email me a sign-in link");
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
  })();
})();