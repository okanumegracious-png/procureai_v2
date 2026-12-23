// static/app.js con
// static/app.js
const API = "/api";

function readCookie(name) {
  const prefix = name + "=";
  const part = document.cookie.split("; ").find(item => item.startsWith(prefix));
  return part ? decodeURIComponent(part.slice(prefix.length)) : "";
}
async function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  const method = (options.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = readCookie("procureai_csrf");
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  return window.fetch(url, { ...options, headers, credentials: "same-origin", cache: "no-store" });
}
function setFormSubmitLabel(form, label) {
  const button = form?.querySelector('button[type="submit"], button:not([type])');
  if (button) button.textContent = label;
}
function showLogin(message = "") {
  document.getElementById("loginScreen").hidden = false;
  const onboarding = document.getElementById("onboardingScreen");
  if (onboarding) onboarding.hidden = true;
  document.getElementById("appShell").hidden = true;
  document.getElementById("loginError").textContent = message;
}
function showApp() {
  document.getElementById("loginScreen").hidden = true;
  const onboarding = document.getElementById("onboardingScreen");
  if (onboarding) onboarding.hidden = true;
  document.getElementById("appShell").hidden = false;
}
const CURRENCY_SYMBOLS = { NGN: "₦", USD: "$", GBP: "£", EUR: "€" };
const CURRENCY_LOCALES = { NGN: "en-NG", USD: "en-US", GBP: "en-GB", EUR: "de-DE" };
let workspaceCurrency = "NGN";
function currencySymbol(code = workspaceCurrency) { return CURRENCY_SYMBOLS[code] || code; }
function currencyLocale() { return CURRENCY_LOCALES[workspaceCurrency] || "en-NG"; }
function setWorkspaceCurrency(code) {
  const next = String(code || "NGN").toUpperCase();
  workspaceCurrency = CURRENCY_SYMBOLS[next] ? next : "NGN";
  document.querySelectorAll("[data-currency-symbol]").forEach(node => { node.textContent = currencySymbol(); });
  document.querySelectorAll("[data-currency-code]").forEach(node => { node.textContent = workspaceCurrency; });
  if (dashboardData && dashboardData.metrics && typeof renderDashboard === "function") renderDashboard();
}

let currentPage = "overview";
let dashboardData = {};
let quoteRecords = [];
let parsedQuoteLineItems = [];
let projectRecords = [];
let projectRecordsLoaded = false;
let projectLoadPromise = null;
let projectRecordsFetchedAt = 0;
let projectTrendsLoaded = false;
let projectTrendsPromise = null;
let activeProjectId = null;
let invoiceRecords = [];
let invoiceRecordsLoaded = false;
let invoiceLoadPromise = null;
let invoiceRecordsFetchedAt = 0;
let invoiceSearchTimer = 0;

// Registers are progressively rendered so a large workspace never inserts
// every row/card into the Android DOM in one navigation frame.
const REGISTER_PAGE_SIZE = 40;
const registerPageState = { requests: 1, suppliers: 1, quotes: 1, orders: 1 };
let registerSearchTimer = 0;
function paginateRegister(type, rows) {
  const page = Math.max(1, Number(registerPageState[type] || 1));
  const end = page * REGISTER_PAGE_SIZE;
  return { items: rows.slice(0, end), remaining: Math.max(0, rows.length - end) };
}
function registerMoreRow(type, remaining, colspan) {
  if (!remaining) return "";
  const next = Math.min(REGISTER_PAGE_SIZE, remaining);
  return `<tr class="register-load-more"><td colspan="${colspan}"><button type="button" class="btn btn-ghost" data-register-more="${type}">Show ${next} more · ${remaining} remaining</button></td></tr>`;
}
function registerMoreCards(type, remaining) {
  if (!remaining) return "";
  const next = Math.min(REGISTER_PAGE_SIZE, remaining);
  return `<div class="register-load-more register-load-more-cards"><button type="button" class="btn btn-ghost" data-register-more="${type}">Show ${next} more · ${remaining} remaining</button></div>`;
}
// --- Navigation ---
document.querySelectorAll(".nav-item").forEach(btn => {
  btn.addEventListener("click", (e) => {
    document.querySelectorAll(".nav-item").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".page").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const page = btn.dataset.page;
    currentPage = page;
    document.getElementById(`page-${page}`).classList.add("active");
    // Paint the destination immediately; build its register on the next frame.
    if (dashboardData && dashboardData.metrics) {
      requestAnimationFrame(() => { if (currentPage === page) renderDashboard(); });
    }
    document.getElementById("crumbTitle").textContent = btn.textContent.trim().split(" ")[0];
    if (page === "overview") loadProjectTrends();
    if (page === "settings") { loadDatabaseBackups(); }
    if (page === "invoices") loadInvoices();
    if (page === "intelligence") loadCustomerIntelligence();
    if (page === "projects") {
      activeProjectId = null;
      document.getElementById("projectWorkspaceView").hidden = true;
      document.getElementById("projectsListView").hidden = false;
      loadProjects();
    }
    if (window.innerWidth < 800) setSidebarOpen(false);
  });
});
document.querySelectorAll("[data-goto]").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelector(`.nav-item[data-page="${btn.dataset.goto}"]`).click();
  });
});
// Overview KPI cards navigate to the relevant register and apply the matching status filter.
document.querySelectorAll("[data-metric-page]").forEach(card => {
  card.addEventListener("click", () => {
    const page = card.dataset.metricPage;
    const filter = card.dataset.metricFilter || "";
    document.querySelector(`.nav-item[data-page="${page}"]`)?.click();
    const filterId = page === "requests" ? "requestStatusFilter" : page === "suppliers" ? "supplierStatusFilter" : "orderStatusFilter";
    const control = document.getElementById(filterId);
    if (control) {
      control.value = filter;
      control.dispatchEvent(new Event("change", {bubbles:true}));
    }
  });
});
const sidebar = document.getElementById("sidebar");
const sidebarScrim = document.getElementById("sidebarScrim");
const mobileMenuButton = document.getElementById("mobileMenu");
function setSidebarOpen(open) {
  sidebar.classList.toggle("open", open);
  if (sidebarScrim) sidebarScrim.classList.toggle("open", open);
  document.body.classList.toggle("nav-open", open);
  if (mobileMenuButton) { mobileMenuButton.setAttribute("aria-expanded", String(open)); mobileMenuButton.setAttribute("aria-label", open ? "Close menu" : "Open menu"); }
}
mobileMenuButton?.addEventListener("click", () => setSidebarOpen(!sidebar.classList.contains("open")));
sidebarScrim?.addEventListener("click", () => setSidebarOpen(false));
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && sidebar.classList.contains("open") && !document.querySelector(".modal-backdrop.open")) setSidebarOpen(false);
});
window.addEventListener("resize", () => { if (window.innerWidth > 800) setSidebarOpen(false); });
document.getElementById("projectStatusFilter").addEventListener("change", renderProjectCards);
document.getElementById("projectCards").addEventListener("click", async event => {
  const create = event.target.closest('[data-modal="projectModal"]');
  if (create) { document.querySelector('.project-page-heading [data-modal="projectModal"]')?.click(); return; }
  const retry = event.target.closest("#retryProjects");
  if (retry) return loadProjects({force:true});
  const remove = event.target.closest("[data-delete-project]");
  if (remove) {
    const projectId = remove.dataset.deleteProject;
    const project = projectRecords.find(item => item.project_id === projectId);
    if (!project || String(project.status).toLowerCase() !== "completed") {
      showToast("Only completed projects can be deleted.", true);
      return;
    }
    const confirmed = window.confirm(
      `Remove "${project.title}" from the project workspace? Its procurement, invoice, job report and audit records will be retained for historical reference.`
    );
    if (!confirmed) return;
    remove.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(projectId)}`, {method:"DELETE"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not delete completed project");
      projectRecords = projectRecords.filter(item => item.project_id !== projectId);
      renderProjectCards();
      await loadProjectTrends({force:true});
      showToast("Completed project removed. Historical records were retained.");
    } catch(error) {
      showToast(error.message, true);
      remove.disabled = false;
    }
    return;
  }
  const unarchive = event.target.closest("[data-unarchive-project]");
  if (unarchive) {
    const projectId = unarchive.dataset.unarchiveProject;
    const project = projectRecords.find(item => item.project_id === projectId);
    if (!project || String(project.status).toLowerCase() !== "terminated") {
      showToast("Only archived projects can be unarchived.", true);
      return;
    }
    if (!window.confirm(`Restore "${project.title}" to the active project workspace? Its previous termination note and audit history will be retained.`)) return;
    unarchive.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(projectId)}/unarchive`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not unarchive project");
      projectRecords = projectRecords.map(item => item.project_id === projectId ? data.project : item);
      renderProjectCards();
      await loadProjectTrends({force:true});
      showToast("Project unarchived and restored to the active workspace.");
    } catch(error) {
      showToast(error.message, true);
      unarchive.disabled = false;
    }
    return;
  }
  const open = event.target.closest("[data-open-project]");
  if (open) openProjectWorkspace(open.dataset.openProject);
});
document.getElementById("backToProjects").addEventListener("click", () => {
  activeProjectId = null;
  document.getElementById("projectWorkspaceView").hidden = true;
  document.getElementById("projectsListView").hidden = false;
  loadProjects();
});
document.getElementById("recalculateProject").addEventListener("click", async () => {
  if (!activeProjectId) return;
  const button = document.getElementById("recalculateProject");
  button.disabled = true;
  try {
    const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/recalculate`, {method:"POST"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not recalculate progress");
    renderProjectWorkspace(data.project);
    showToast("Project progress recalculated");
  } catch(error) { showToast(error.message,true); }
  finally { button.disabled = false; }
});
document.getElementById("projectWorkspaceContent").addEventListener("click", async event => {
  const closeButton = event.target.closest("[data-close-project]");
  if (closeButton && activeProjectId) {
    if (!window.confirm("Close this project as completed? It will remain available for historical records and monthly trends.")) return;
    closeButton.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/complete`, {
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({completion_note:"Marked complete by project administrator."})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not close project");
      renderProjectWorkspace(data.project);
      await loadProjects({force:true});
      await loadProjectTrends({force:true});
      showToast("Project closed and added to completion trends");
    } catch(error) { showToast(error.message,true); }
    finally { if (closeButton.isConnected) closeButton.disabled = false; }
    return;
  }
  const terminateButton = event.target.closest("[data-terminate-project]");
  if (terminateButton && activeProjectId) {
    const note = window.prompt("Optional: record why this project is being terminated. Existing records will be retained.");
    if (note === null) return;
    if (!window.confirm("Terminate and archive this project? New work will be blocked, but all existing requests, quotations, purchase orders, invoices, reports and audit history will be retained.")) return;
    terminateButton.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/terminate`, {
        method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({termination_note:note})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not terminate project");
      renderProjectWorkspace(data.project);
      await loadProjects({force:true});
      showToast("Project terminated and archived. Existing records were retained.");
    } catch(error) { showToast(error.message,true); }
    finally { if (terminateButton.isConnected) terminateButton.disabled = false; }
    return;
  }
  const unarchiveButton = event.target.closest("[data-unarchive-project-workspace]");
  if (unarchiveButton && activeProjectId) {
    if (!window.confirm("Restore this archived project to active status? Its previous termination note and audit history will be retained.")) return;
    unarchiveButton.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/unarchive`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not unarchive project");
      renderProjectWorkspace(data.project);
      await loadProjects({force:true});
      await loadProjectTrends({force:true});
      showToast("Project unarchived and restored to the active workspace.");
    } catch(error) {
      showToast(error.message, true);
      unarchiveButton.disabled = false;
    }
    return;
  }
  const requestRow = event.target.closest("[data-open-project-request]");
  if (requestRow) {
    if (requestRow.tagName === "TR" && event.target.closest("button") && !event.target.closest("[data-open-project-request]")) return;
    const requestId = Number(requestRow.dataset.openProjectRequest);
    const requestsResponse = await apiFetch(`${API}/requests`);
    const requestsData = await requestsResponse.json();
    if (!requestsResponse.ok) throw new Error(requestsData.detail || "Could not load purchase request details");
    const requestRecord = (requestsData.requests || []).find(item => Number(item.id) === requestId);
    if (!requestRecord) { showToast("This purchase request could not be found. Refresh the project workspace and try again.", true); return; }
    const form = document.getElementById("requestForm");
    form.reset();
    await populateRequestProjects(activeProjectId);
    form.elements.project_id.value = activeProjectId;
    for (const key of ["material","category","quantity","site","required_by","priority","additional_information"]) {
      if (form.elements[key]) form.elements[key].value = requestRecord[key] ?? "";
    }
    const unit = form.elements.unit;
    if (unit) {
      const known = [...unit.options].some(option => option.value === requestRecord.unit);
      unit.value = known ? requestRecord.unit : "other";
      if (!known && form.elements.custom_unit) form.elements.custom_unit.value = requestRecord.unit || "";
      syncRequestCustomUnit();
    }
    form.dataset.requestId = String(requestId);
    document.querySelector("#requestModal .modal-head h2").textContent = "Edit purchase request · " + requestRecord.code;
    setFormSubmitLabel(form, "Save changes");
    document.getElementById("requestModal").classList.add("open");
    return;
  }
  const button = event.target.closest("[data-add-project-request]");
  if (!button || !activeProjectId) return;
  const form = document.getElementById("requestForm");
  form.reset();
  delete form.dataset.requestId;
  setFormSubmitLabel(form, "Create request");
  await populateRequestProjects(activeProjectId);
  form.elements.project_id.value = activeProjectId;
  document.querySelector("#requestModal .modal-head h2").textContent = "Add purchase request to project";
  document.getElementById("requestModal").classList.add("open");
});
document.getElementById("projectWorkspaceContent").addEventListener("keydown", event => {
  const row = event.target.closest("tr[data-open-project-request]");
  if (!row || !["Enter"," "].includes(event.key)) return;
  event.preventDefault();
  row.click();
});
document.getElementById("projectWorkspaceContent").addEventListener("submit", async event => {
  if (event.target.id === "projectLinkQuotationForm") {
    event.preventDefault();
    const form = event.target;
    const quoteId = form.elements.quote_id.value;
    if (!quoteId || !activeProjectId) return;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/quotations/${quoteId}`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not link quotation");
      renderProjectWorkspace(data.project);
      showToast("Quotation linked to project");
    } catch (error) { showToast(error.message, true); }
    finally { if (button.isConnected) button.disabled = false; }
    return;
  }
  if (event.target.id !== "projectUpdateForm") return;
  event.preventDefault();
  const form = event.target;
  const payload = Object.fromEntries(new FormData(form).entries());
  payload.progress_percent = Number(payload.progress_percent || 0);
  payload.completed_milestones = [...form.querySelectorAll('input[name="completed_milestones"]:checked')].map(input => input.value);
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/updates`, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not save project update");
    renderProjectWorkspace(data.project);
    showToast("Daily project update saved");
  } catch(error) { showToast(error.message,true); }
  finally { button.disabled = false; }
});
document.getElementById("projectForm").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form).entries());
  payload.deliverables = String(payload.deliverables || "").split("\n").map(value=>value.trim()).filter(Boolean);
  payload.estimated_budget = Number(payload.estimated_budget || 0);
  payload.expected_duration_days = Number(payload.expected_duration_days || 30);
  payload.planned_purchase_requests = Number(payload.planned_purchase_requests || 0);
  const startDate = new Date(payload.start_date + "T00:00:00");
  const durationDue = new Date(startDate); durationDue.setDate(durationDue.getDate() + payload.expected_duration_days);
  const enteredDue = new Date(payload.due_date + "T00:00:00");
  if (payload.expected_duration_days > 0 && (!payload.due_date || Math.abs((enteredDue-durationDue)/86400000) > 1)) {
    payload.due_date = durationDue.toISOString().slice(0,10);
  }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const response = await apiFetch(`${API}/projects`, {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not create project");
    form.reset();
    document.getElementById("projectModal").classList.remove("open");
    showToast("Project workspace created");
    await loadProjects({force:true});
    await openProjectWorkspace(data.project.project_id);
  } catch(error) { showToast(error.message,true); }
  finally { button.disabled = false; }
});
// --- Data Fetching ---
async function populateRequestProjects(selectedProjectId = "") {
  const select = document.getElementById("requestProjectId");
  if (!select) return;
  select.innerHTML = '<option value="">Loading projects…</option>';
  try {
    const response = await apiFetch(API + "/projects");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load project workspaces");
    const projects = data.projects || [];
    projectRecords = projects;
    const available = projects.filter(project => String(project.status || "").toLowerCase() !== "completed");
    select.innerHTML = '<option value="">Select a project workspace</option>' + available.map(project =>
      '<option value="' + escapeHtml(project.project_id) + '">' + escapeHtml(project.title) + ' · ' + escapeHtml(project.project_id) + '</option>'
    ).join("");
    if (selectedProjectId) select.value = selectedProjectId;
    if (!available.length) select.innerHTML = '<option value="">Create a project workspace first</option>';
  } catch (error) {
    select.innerHTML = '<option value="">Could not load projects — close and try again</option>';
    showToast(error.message, true);
  }
}
async function fetchDashboard() {
  // Fetch independent workspace registers together to avoid serial network waits on mobile.
  const [dashboardResponse, quoteResponse, rfqResponse, invoiceResponse] = await Promise.all([
    apiFetch(`${API}/dashboard`),
    apiFetch(`${API}/quotes`),
    apiFetch(`${API}/rfq/status`),
    apiFetch(`${API}/invoices`)
  ]);
  if (!dashboardResponse.ok) throw new Error("Could not load the workspace dashboard.");
  const [data, quoteData, rfqData, invoiceData] = await Promise.all([
    dashboardResponse.json(),
    quoteResponse.ok ? quoteResponse.json() : Promise.resolve({quotes:[]}),
    rfqResponse.ok ? rfqResponse.json() : Promise.resolve({requests:[]}),
    invoiceResponse.ok ? invoiceResponse.json() : Promise.resolve({invoices:[]})
  ]);
  dashboardData = data || {};
  quoteRecords = quoteData.quotes || [];
  dashboardData.rfqStatus = Object.fromEntries((rfqData.requests || []).map(item => [String(item.request_id), item]));
  invoiceRecords = invoiceData.invoices || [];
  renderDashboard();
  window.dispatchEvent(new CustomEvent("procureai:dashboard-ready", {detail: {metrics: dashboardData.metrics || {}, requests: dashboardData.requests || [], suppliers: dashboardData.suppliers || [], orders: dashboardData.orders || [], quotes: quoteRecords || []}}));
}
function projectDate(value) {
  if (!value) return "Not set";
  const parsed = new Date(value + "T00:00:00");
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString("en-GB", {day:"numeric",month:"short",year:"numeric"});
}
function dueBadge(status, label) {
  const tone = status === "overdue" ? "overdue" : status === "due_soon" || status === "due_today" ? "soon" : status === "complete" ? "complete" : status === "unscheduled" ? "unscheduled" : "ontime";
  return `<span class="project-due-badge ${tone}">${escapeHtml(label || "No due date")}</span>`;
}
async function loadProjects({force = false} = {}) {
  const grid = document.getElementById("projectCards");
  if (!grid) return;
  const fresh = projectRecordsLoaded && Date.now() - projectRecordsFetchedAt < 30000;
  if (projectRecordsLoaded) renderProjectCards();
  if (fresh && !force) return;
  if (projectLoadPromise) return projectLoadPromise;
  if (!projectRecordsLoaded) grid.innerHTML = '<div class="project-loading">Loading project workspaces…</div>';
  projectLoadPromise = (async () => {
    try {
      const response = await apiFetch(`${API}/projects`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not load projects");
      projectRecords = data.projects || [];
      projectRecordsLoaded = true;
      projectRecordsFetchedAt = Date.now();
      if (currentPage === "projects") renderProjectCards();
    } catch (error) {
      if (!projectRecordsLoaded) {
        grid.innerHTML = `<div class="project-empty"><h3>Projects could not be loaded</h3><p>${escapeHtml(error.message)}</p><button class="btn btn-ghost" id="retryProjects">Try again</button></div>`;
      } else if (currentPage === "projects") {
        showToast("Showing saved project data. Refresh when your connection is stable.", true);
      }
    }
  })();
  try { await projectLoadPromise; }
  finally { projectLoadPromise = null; }
}
async function loadProjectTrends({force = false} = {}) {
  const panel = document.getElementById("projectTrendsPanel");
  if (!panel || (projectTrendsLoaded && !force)) return;
  if (projectTrendsPromise) return projectTrendsPromise;
  projectTrendsPromise = (async () => {
    try {
      const response = await apiFetch(`${API}/projects/trends`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not load completion trends");
      const months = data.months || [];
      const maxCount = Math.max(1,...months.map(item=>Number(item.count||0)));
      const featured = data.project_of_the_month;
      panel.innerHTML = `
        <div class="project-trends-head"><div><span class="eyebrow">DELIVERY PERFORMANCE</span><h2>Project completion trends</h2><p>Track projects formally closed as completed. Only closed projects count toward these figures.</p></div><div class="project-trends-total"><strong>${Number(data.completed_this_month||0)}</strong><span>completed in ${escapeHtml(data.current_month)}</span></div></div>
        <div class="project-month-feature">${featured ? `
          <div class="project-month-cup"><i class="hgi-stroke hgi-sparkles" aria-hidden="true"></i></div><div class="project-month-copy"><span class="eyebrow">PROJECT OF THE MONTH · ${escapeHtml(data.current_month)}</span><h3>${escapeHtml(featured.title)}</h3><p>${escapeHtml(featured.client_name || "Client not specified")} · Completed ${new Date(featured.completed_at).toLocaleDateString("en-GB",{day:"numeric",month:"short",year:"numeric"})}</p><small>Closed by ${escapeHtml(featured.closed_by || "Workspace user")}</small></div>
        ` : `<div class="project-month-cup"><i class="hgi-stroke hgi-sparkles" aria-hidden="true"></i></div><div class="project-month-copy"><span class="eyebrow">PROJECT OF THE MONTH</span><h3>No completed project yet</h3><p>Close a finished project to feature it here and include it in the monthly trends.</p></div>`}</div>
        <div class="project-trend-chart"><div class="project-trend-chart-head"><b>Monthly completions</b><span>Last 12 months</span></div><div class="project-trend-bars">${months.map(item=>`<div class="project-trend-column" title="${escapeHtml(item.label)}: ${Number(item.count)} completed"><div class="project-trend-bar-track"><i style="height:${Math.max(item.count?8:0,Number(item.count||0)/maxCount*100)}%"></i></div><b>${Number(item.count||0)}</b><small>${escapeHtml(item.label.split(" ")[0])}</small></div>`).join("")}</div></div>
        <div class="project-trend-history"><b>Completed projects by month</b><div>${months.filter(item=>item.count).slice().reverse().map(item=>`<span><strong>${escapeHtml(item.label)}</strong><small>${item.projects.map(p=>escapeHtml(p.title)).join(" · ")}</small><em>${item.count}</em></span>`).join("") || '<p class="project-muted">No projects have been closed yet.</p>'}</div></div>`;
      projectTrendsLoaded = true;
    } catch(error) {
      if (!projectTrendsLoaded) panel.innerHTML = `<div class="project-empty"><h3>Trends unavailable</h3><p>${escapeHtml(error.message)}</p></div>`;
    }
  })();
  try { await projectTrendsPromise; }
  finally { projectTrendsPromise = null; }
}
function renderProjectCards() {
  const grid = document.getElementById("projectCards");
  const filter = document.getElementById("projectStatusFilter")?.value || "all";
  const filteredProjects = projectRecords.filter(project => {
    const status = String(project.status || "").toLowerCase();
    const completed = status === "completed";
    const terminated = status === "terminated";
    return filter === "all" || (filter === "completed" && completed) || (filter === "terminated" && terminated) || (filter === "uncompleted" && !completed && !terminated);
  });
  document.getElementById("projectCount").textContent = `${filteredProjects.length} ${filteredProjects.length === 1 ? "project" : "projects"}`;
  if (!filteredProjects.length) {
    const message = filter === "completed" ? "No completed projects yet." : filter === "terminated" ? "No terminated projects." : filter === "uncompleted" ? "No uncompleted projects. Great work!" : "No project workspaces yet.";
    grid.innerHTML = `<div class="project-empty"><span><i class="hgi-stroke hgi-dashboard-circle" aria-hidden="true"></i></span><h3>${escapeHtml(message)}</h3><p>${filter === "all" ? "Create your first project to get started." : "Try another filter or update a project's completion status."}</p>${filter === "all" ? '<button class="btn btn-primary" data-modal="projectModal">Create first project</button>' : ""}</div>`;
    return;
  }
  grid.innerHTML = filteredProjects.map(project => `
    <article class="project-card">
      <div class="project-card-top"><span class="project-status">${escapeHtml((project.status || "active").replace("_"," "))}</span>${dueBadge(project.due_status,project.due_label)}</div>
      <h3>${escapeHtml(project.title)}</h3><p class="project-client">${escapeHtml(project.client_name || "Client not specified")}</p>
      <div class="project-card-meta"><span>Lead</span><b>${escapeHtml(project.procurement_lead || "Unassigned")}</b><span>Purchase requests</span><b>${Number(project.purchase_requests_count || 0)}</b></div>
      <div class="project-card-progress"><div><span>Overall progress</span><b>${Number(project.progress_percent || 0).toFixed(0)}%</b></div><div class="project-progress-track"><i style="width:${Math.max(0,Math.min(100,Number(project.progress_percent||0)))}%"></i></div></div>
      <div class="project-card-footer"><span>Due ${projectDate(project.due_date)}</span><div class="project-card-actions"><button type="button" class="text-btn" data-open-project="${escapeHtml(project.project_id)}">Open workspace <i class="hgi-stroke hgi-arrow-right-01" aria-hidden="true"></i></button>${String(project.status || "").toLowerCase() === "completed" ? `<button type="button" class="btn btn-danger project-delete-btn" data-delete-project="${escapeHtml(project.project_id)}" aria-label="Delete completed project">Delete</button>` : String(project.status || "").toLowerCase() === "terminated" ? `<button type="button" class="btn btn-secondary project-unarchive-btn" data-unarchive-project="${escapeHtml(project.project_id)}">Unarchive</button>` : ""}</div></div>
    </article>`).join("");
}
async function openProjectWorkspace(projectId) {
  activeProjectId = projectId;
  document.getElementById("projectsListView").hidden = true;
  document.getElementById("projectWorkspaceView").hidden = false;
  const container = document.getElementById("projectWorkspaceContent");
  container.innerHTML = '<div class="project-loading">Loading project overview and activity…</div>';
  try {
    const response = await apiFetch(`${API}/projects/${encodeURIComponent(projectId)}/overview`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load project workspace");
    renderProjectWorkspace(data.project);
  } catch (error) {
    container.innerHTML = `<div class="project-empty"><h3>Workspace unavailable</h3><p>${escapeHtml(error.message)}</p></div>`;
  }
}
function renderProjectWorkspace(project) {
  const container = document.getElementById("projectWorkspaceContent");
  const projectLocked = ["completed","terminated"].includes(String(project.status || "").toLowerCase());
  const milestones = project.milestones || [];
  const updates = project.updates || [];
  const deliverables = project.deliverables || [];
  const progress = Math.max(0,Math.min(100,Number(project.progress_percent || 0)));
  const latestReported = updates.length ? Number(updates[0].progress_percent || 0) : 0;
  const purchaseRequests = project.purchase_requests || [];
  const purchaseRequestsMarkup = purchaseRequests.length ? `<div class="project-request-table-wrap"><table class="project-request-table"><thead><tr><th>REFERENCE</th><th>ITEM / MATERIAL</th><th>QUANTITY</th><th>REQUIRED BY</th><th>PRIORITY</th><th>STATUS</th></tr></thead><tbody>${purchaseRequests.map(r => `<tr class="project-request-row" ${projectLocked ? "" : `data-open-project-request="${Number(r.id)}" tabindex="0" role="button" aria-label="Open and edit ${escapeHtml(r.code)} — ${escapeHtml(r.material)}"`}><td><b>${escapeHtml(r.code)}</b></td><td><b>${escapeHtml(r.material)}</b><small>${escapeHtml(r.category)}</small>${projectLocked ? "" : '<small class="project-request-hint">Tap to open / edit</small>'}</td><td>${escapeHtml(r.quantity)} ${escapeHtml(r.unit)}</td><td>${projectDate(r.required_by)}</td><td><span class="project-request-priority ${String(r.priority).toLowerCase()==="urgent"?"urgent":""}">${escapeHtml(r.priority)}</span></td><td><span class="project-request-status">${escapeHtml(r.status)}</span></td></tr>`).join("")}</tbody></table></div>` : '<div class="project-feed-empty">No purchase requests have been added to this project yet. Add the first request to start tracking procurement requirements here.</div>';
  const milestoneMarkup = milestones.map(item => `
    <div class="project-milestone ${item.completed ? "is-complete" : ""}">
      <span class="project-milestone-check">${item.completed ? '<i class="hgi-stroke hgi-checkmark-circle-02" aria-hidden="true"></i>' : ''}</span><div><b>${escapeHtml(item.label)}</b><small>${item.completed ? "Completed" + (item.completed_at ? " · " + projectDate(item.completed_at.slice(0,10)) : "") : "Awaiting completion"}</small></div><strong>${Number(item.weight || 0)}%</strong>
    </div>`).join("");
  const updateMarkup = updates.length ? updates.map(item => `
    <article class="project-update-item">
      <div class="project-update-avatar">${escapeHtml((item.author || "U").slice(0,1).toUpperCase())}</div>
      <div class="project-update-body"><div class="project-update-meta"><b>${escapeHtml(item.author)}</b><span>${escapeHtml(item.update_type.replace("_"," "))}</span><time>${new Date(item.created_at).toLocaleString("en-GB",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"})}</time></div>
      <div class="project-update-status">${escapeHtml(item.status)} · Reported workstream progress ${Number(item.progress_percent).toFixed(0)}%</div>
      ${item.field_notes ? `<p>${escapeHtml(item.field_notes)}</p>` : ""}
      ${item.blockers ? `<div class="project-update-blocker"><b>Blocker</b><p>${escapeHtml(item.blockers)}</p></div>` : ""}
      ${item.next_steps ? `<div class="project-update-next"><b>Next steps</b><p>${escapeHtml(item.next_steps)}</p></div>` : ""}
      ${item.completed_milestones?.length ? `<small class="project-update-milestones">Milestones completed: ${item.completed_milestones.map(escapeHtml).join(", ")}</small>` : ""}
      </div>
    </article>`).join("") : '<div class="project-feed-empty">No daily updates yet. Record the first field or procurement update below.</div>';
  container.innerHTML = `
    <section class="project-workspace-hero" data-project-status="${escapeHtml(project.status || "active")}">
      <div><div class="eyebrow">PROJECT WORKSPACE · ${escapeHtml(project.project_id)}</div><h1>${escapeHtml(project.title)}</h1><p>${escapeHtml(project.client_name || "Client not specified")} · Procurement lead: ${escapeHtml(project.procurement_lead || "Unassigned")}</p></div>
      <div class="project-hero-due">${dueBadge(project.due_status,project.due_label)}<small>${project.completed_at ? "Completed " + projectDate(project.completed_at.slice(0,10)) : "Target completion · " + projectDate(project.due_date)}</small>${project.status === "completed" ? '<span class="project-closed-label">Project completed</span>' : project.status === "terminated" ? '<span class="project-closed-label">Archived / terminated</span><button type="button" class="btn btn-secondary project-unarchive-workspace-btn" data-unarchive-project-workspace>Unarchive project</button>' : '<button type="button" class="btn btn-primary project-close-btn" data-close-project>Close project</button>'}</div>
    </section>
${project.status === "completed" ? `<div class="project-closure-notice"><b>Project completed and closed</b><span>Closed by ${escapeHtml(project.closed_by || "Workspace user")} on ${projectDate((project.completed_at || "").slice(0,10))}. This project remains available for reporting and reference.</span></div>` : ""}
    ${project.status === "terminated" ? `<div class="project-closure-notice"><b>Project terminated and archived</b><span>Archived by ${escapeHtml(project.terminated_by || "Workspace user")} on ${projectDate((project.terminated_at || "").slice(0,10))}. Existing procurement records and reports are retained.</span>${project.termination_note ? `<p>${escapeHtml(project.termination_note)}</p>` : ""}</div>` : ""}
    <section class="project-intake-details">
      <div class="project-section-heading"><div><span class="eyebrow">PROJECT BRIEF</span><h2>Project requirements</h2></div></div>
      <div class="project-intake-grid">
        <div><span>Location</span><b>${escapeHtml(project.project_location || "Not provided")}</b></div>
        <div><span>Category</span><b>${escapeHtml(project.project_category || "Not provided")}</b></div>
        <div><span>Estimated budget</span><b>${currencySymbol()}${Number(project.estimated_budget || 0).toLocaleString(currencyLocale(),{maximumFractionDigits:0})}</b></div>
        <div><span>Expected duration</span><b>${Number(project.expected_duration_days || 0)} days</b></div>
        <div><span>Priority</span><b>${escapeHtml((project.priority || "medium").toUpperCase())}</b></div>
        <div><span>Status</span><b>${escapeHtml((project.status || "active").replace("_"," ").toUpperCase())}</b></div>
        <div><span>Planned purchase requests</span><b>${Number(project.planned_purchase_requests || 0)}</b></div>
        <div><span>Requests created</span><b>${Number(project.purchase_requests_count || 0)}</b></div>
      </div>
    </section>
    <section class="project-overview-grid">
      <article class="project-overview-card project-summary-card"><span class="eyebrow">PROJECT INTRODUCTION</span><h2>Overview & scope</h2><div class="project-reading-panel"><p>${escapeHtml(project.executive_summary || "No executive summary has been added.")}</p></div><div class="project-client-details"><b>Client / agency</b><span>${escapeHtml(project.client_name || "Not specified")}</span><b>Agency details</b><span>${escapeHtml(project.agency_details || "Not provided")}</span><b>Procurement lead</b><span>${escapeHtml(project.procurement_lead || "Unassigned")}</span></div></article>
      <article class="project-overview-card project-progress-card"><span class="eyebrow">DELIVERY HEALTH</span><h2>Project progress</h2><div class="project-progress-number">${progress.toFixed(0)}<small>%</small></div><div class="project-progress-track large"><i style="width:${progress}%"></i></div><div class="project-progress-legend"><span>Milestones <b>${Number(project.progress_breakdown?.milestones || 0).toFixed(0)}%</b></span><span>Daily updates <b>${Number(project.progress_breakdown?.daily_updates || 0).toFixed(0)}%</b></span></div><p>Calculated from 5 procurement milestones (60%) and the latest reported workstream progress (40%). Milestones update automatically when their procurement actions are completed.</p></article>
    </section>
    <section class="project-overview-card project-timeline-card"><div class="project-section-heading"><div><span class="eyebrow">TIMELINE & DUE DATE TRACKER</span><h2>Procurement milestones</h2></div><div class="project-date-pair"><span>Start <b>${projectDate(project.start_date)}</b></span><span>Due <b>${projectDate(project.due_date)}</b></span></div></div><div class="project-milestones">${milestoneMarkup}</div></section>
    <section class="project-overview-card project-purchase-requests-card">
      <div class="project-section-heading"><div><span class="eyebrow">PROJECT PROCUREMENT</span><h2>Purchase requests</h2><p>Manage multiple independent material and service requests under this project.</p></div><div class="project-request-actions"><span class="project-deliverable-count">${purchaseRequests.length} requests</span>${projectLocked ? '<span class="project-closed-label">Project closed</span>' : '<button type="button" class="btn btn-primary" data-add-project-request><i class="hgi-stroke hgi-plus" aria-hidden="true"></i> Add request</button>'}</div></div>
      <div class="project-request-list">${purchaseRequestsMarkup}</div>
    </section>
    <section class="project-overview-card project-buyer-confirmation-card">
      <div class="project-section-heading"><div><span class="eyebrow">PROCUREMENT GATE · STAGE 3</span><h2>Buyer confirmation</h2><p>Capture the buyer's actual decision on requirements, budget and delivery.</p></div><div class="buyer-confirmation-heading-actions"><span class="project-deliverable-count" id="buyerConfirmationStatus">Loading status…</span>${projectLocked ? "" : '<button type="button" class="btn btn-secondary buyer-confirmation-toggle" id="toggleBuyerConfirmation"><i class="hgi-stroke hgi-plus" aria-hidden="true"></i> Record confirmation</button>'}</div></div>
      <div id="buyerConfirmationHistory" class="project-linked-quote-list"><div class="project-feed-empty">Loading confirmation history…</div></div>
      ${projectLocked ? '<p class="project-muted">This project is closed. Buyer confirmation records are read-only.</p>' : `<form id="buyerConfirmationForm" class="project-link-quote-form buyer-confirmation-form" hidden>
        <label>Buyer name<input name="buyer_name" required minlength="2" maxlength="200" placeholder="Name of the person who responded"></label>
        <label>Buyer organisation<input name="organisation" maxlength="200" placeholder="Organisation / department (optional)"></label>
        <label>Response received through<select name="channel" required><option value="email">Email</option><option value="whatsapp">WhatsApp</option><option value="phone">Phone call</option></select></label>
        <label>Buyer response<select name="status" required><option value="confirmed">Confirmed — requirements accepted</option><option value="changes_requested">Changes requested</option><option value="rejected">Rejected — do not proceed</option></select></label>
        <label>Requirements confirmed / changes requested<textarea name="requirements_confirmed" rows="3" required placeholder="Record specifications, quantities, scope or requested amendments"></textarea></label>
        <label>Budget and delivery acceptance<select name="budget_delivery_accepted" required><option value="yes">Accepted</option><option value="conditional">Accepted with conditions</option><option value="no">Not accepted</option><option value="not_discussed">Not discussed</option></select></label>
        <label>Buyer comments / conditions<textarea name="comments" rows="2" placeholder="Optional additional instructions, conditions or reference to the email / call"></textarea></label>
        <button class="btn btn-primary" type="submit">Save buyer confirmation</button>
      </form>`}
    </section>
    <section class="project-overview-card project-deliverables-card"><div class="project-section-heading"><div><span class="eyebrow">EXPECTED OUTPUTS</span><h2>Key deliverables</h2></div><span class="project-deliverable-count">${deliverables.length} items</span></div>${deliverables.length ? '<ul class="project-deliverables">'+deliverables.map(item=>'<li>'+escapeHtml(item)+'</li>').join("")+'</ul>' : '<p class="project-muted">No deliverables have been listed.</p>'}</section>
    <section class="project-overview-card project-linked-quotes">
      <div class="project-section-heading"><div><span class="eyebrow">COMMERCIAL RECORDS</span><h2>Linked quotations</h2><p>Attach quotations already recorded in ProcureAI without changing their original purchase request.</p></div><span class="project-deliverable-count">${(project.linked_quotations || []).length} linked</span></div>
      ${projectLocked ? '<p class="project-muted">This project is closed. Linked quotations are retained as read-only records.</p>' : `<form id="projectLinkQuotationForm" class="project-link-quote-form">
        <label>Choose an existing quotation<select name="quote_id" id="projectQuotationSelect" required><option value="">Loading available quotations…</option></select></label>
        <button class="btn btn-primary" type="submit">Link quotation to project</button>
      </form>`}
      <div class="project-linked-quote-list">${(project.linked_quotations || []).length ? project.linked_quotations.map(q=>`
        <article class="project-linked-quote-row">
          <div><b>#${q.id} · ${escapeHtml(q.supplier)}</b><span>${escapeHtml(q.request_code)} · ${escapeHtml(q.material)}</span></div>
          <div><b>${formatMoney(q.total_landed)}</b><span>${Number(q.lead_days)} day lead time</span></div>
          <button type="button" class="text-btn danger" data-unlink-project-quote="${q.id}">Unlink</button>
        </article>`).join("") : '<div class="project-feed-empty">No quotations linked to this project yet.</div>'}</div>
    </section>
    <section class="project-activity-layout">
      <article class="project-overview-card project-feed-card"><div class="project-section-heading"><div><span class="eyebrow">TEAM JOURNAL</span><h2>Daily activity log</h2><p>Field notes, procurement updates, blockers and next actions.</p></div><span class="project-deliverable-count">${updates.length} entries</span></div><div class="project-update-feed">${updateMarkup}</div></article>
      <article class="project-overview-card project-update-form-card"><span class="eyebrow">TEAM JOURNAL</span><h2>${projectLocked ? "Project updates locked" : "Submit daily update"}</h2><p class="project-muted">${projectLocked ? "This project is closed. Historical updates remain available above." : "Your signed-in account is recorded automatically as the author."}</p>
        ${projectLocked ? ""  : `<form id="projectUpdateForm">
          <label>Update type<select name="update_type"><option value="daily">Daily update</option><option value="field_note">Field note</option><option value="blocker">Blocker / issue</option><option value="milestone">Milestone update</option></select></label>
          <label>Current status<input name="status" maxlength="80" value="In progress" required></label>
          <label>Reported workstream progress <strong id="projectReportedProgressValue">${latestReported}%</strong><input name="progress_percent" type="range" min="0" max="100" value="${latestReported}" step="5" id="projectReportedProgress"></label>
          <label>Field notes<textarea name="field_notes" rows="4" placeholder="What was completed today? Include inspections, supplier contact, site findings…"></textarea></label>
          <label>Blockers / risks<textarea name="blockers" rows="2" placeholder="Delays, access issues, missing documents or dependencies"></textarea></label>
          <label>Next steps<textarea name="next_steps" rows="2" placeholder="Actions planned for the next work period"></textarea></label>
          <div class="project-milestone-checklist"><b>Mark milestones completed</b>${milestones.map(item=>`<label class="project-check-option"><input type="checkbox" name="completed_milestones" value="${escapeHtml(item.key)}" ${item.completed ? "disabled" : ""}><span>${escapeHtml(item.label)}${item.completed ? " · already complete" : ""}</span></label>`).join("")}</div>
          <button class="btn btn-primary project-submit-update" type="submit">Post project update</button>
        </form>`}
      </article>
    </section>
`;
  const buyerToggle = document.getElementById("toggleBuyerConfirmation");
  const buyerForm = document.getElementById("buyerConfirmationForm");
  if (buyerToggle && buyerForm) {
    buyerToggle.setAttribute("aria-controls", "buyerConfirmationForm");
    buyerToggle.setAttribute("aria-expanded", "false");
    buyerToggle.addEventListener("click", () => {
      buyerForm.hidden = !buyerForm.hidden;
      buyerToggle.setAttribute("aria-expanded", String(!buyerForm.hidden));
      buyerToggle.textContent = buyerForm.hidden
        ? (buyerForm.dataset.saved === "yes" ? "Edit confirmation" : "Record confirmation")
        : "− Close form";
      if (!buyerForm.hidden) buyerForm.querySelector("input[name=buyer_name]")?.focus();
    });
  }
  const progressInput = document.getElementById("projectReportedProgress");
  progressInput?.addEventListener("input", () => { document.getElementById("projectReportedProgressValue").textContent = progressInput.value + "%"; });
  loadProjectQuotationOptions(project.project_id);
  loadBuyerConfirmations(project.project_id);

  buyerForm?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = buyerForm.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const payload = Object.fromEntries(new FormData(buyerForm).entries());
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(project.project_id)}/buyer-confirmations`, {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not save buyer confirmation");
      showToast("Buyer confirmation saved");
      await loadBuyerConfirmations(project.project_id);
      buyerForm.hidden = true;
      const toggle = document.getElementById("toggleBuyerConfirmation");
      if (toggle) {
        toggle.textContent = "Edit confirmation";
        toggle.setAttribute("aria-expanded", "false");
      }
    } catch(error) { showToast(error.message,true); }
    finally { button.disabled = false; }
  });
}
async function loadBuyerConfirmations(projectId) {
  const status = document.getElementById("buyerConfirmationStatus");
  const history = document.getElementById("buyerConfirmationHistory");
  const form = document.getElementById("buyerConfirmationForm");
  if (!status || !history) return;
  try {
    const response = await apiFetch(`${API}/projects/${encodeURIComponent(projectId)}/buyer-confirmations`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load buyer confirmation");
    const latest = data.latest;
    status.textContent = !latest ? "Not confirmed" : latest.status === "confirmed" ? "Buyer confirmed" : latest.status === "changes_requested" ? "Changes requested" : "Rejected";
    status.className = "project-deliverable-count " + (!latest ? "buyer-status-pending" : latest.status === "confirmed" ? "buyer-status-confirmed" : "buyer-status-attention");
    history.innerHTML = latest ? (() => {
      const channel = {email:"Email",whatsapp:"WhatsApp",phone:"Phone"}[latest.channel] || latest.channel;
      const outcome = {confirmed:"Confirmed",changes_requested:"Changes requested",rejected:"Rejected"}[latest.status] || latest.status;
      const acceptance = {yes:"Accepted",no:"Not accepted",conditional:"Accepted with conditions",not_discussed:"Not discussed"}[latest.budget_delivery_accepted] || latest.budget_delivery_accepted;
      return `<article class="project-linked-quote-row buyer-confirmation-record"><div><b>${escapeHtml(latest.buyer_name)} · ${escapeHtml(outcome)}</b><span>${escapeHtml(latest.organisation || "Organisation not specified")} · ${escapeHtml(channel)} · Budget / delivery: ${escapeHtml(acceptance)}</span><p>${escapeHtml(latest.requirements_confirmed)}</p>${latest.comments ? `<small>${escapeHtml(latest.comments)}</small>` : ""}</div><div><b>Last updated ${new Date(latest.recorded_at).toLocaleString("en-GB")}</b><span>By ${escapeHtml(latest.recorded_by)}</span></div></article>`;
    })() : '<div class="project-feed-empty">No buyer confirmation saved yet. Complete the form below once the buyer has responded.</div>';
    if (form && latest) {
      for (const [name, value] of Object.entries(latest)) {
        const field = form.elements.namedItem(name);
        if (field && ["buyer_name","organisation","channel","status","requirements_confirmed","budget_delivery_accepted","comments"].includes(name)) field.value = value ?? "";
      }
      const submit = form.querySelector('button[type="submit"]');
      if (submit) submit.textContent = "Update buyer confirmation";
      form.dataset.saved = "yes";
      form.hidden = true;
      const toggle = document.getElementById("toggleBuyerConfirmation");
      if (toggle) {
        toggle.textContent = "Edit confirmation";
        toggle.setAttribute("aria-expanded", "false");
      }
    } else if (form) {
      const submit = form.querySelector('button[type="submit"]');
      if (submit) submit.textContent = "Save buyer confirmation";
      form.dataset.saved = "no";
      form.hidden = true;
      const toggle = document.getElementById("toggleBuyerConfirmation");
      if (toggle) {
        toggle.textContent = "Record confirmation";
        toggle.setAttribute("aria-expanded", "false");
      }
    }
  } catch(error) {
    status.textContent = "Unavailable";
    history.innerHTML = `<div class="project-feed-empty">${escapeHtml(error.message)}</div>`;
  }
}
async function loadProjectQuotationOptions(projectId) {
  const select = document.getElementById("projectQuotationSelect");
  if (!select) return;
  try {
    const response = await apiFetch(`${API}/projects/${encodeURIComponent(projectId)}/quotations`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load quotations");
    const available = (data.quotations || []).filter(q => !q.already_linked);
    select.innerHTML = '<option value="">Select a quotation…</option>' + available.map(q =>
      `<option value="${q.id}">#${q.id} · ${escapeHtml(q.supplier)} · ${escapeHtml(q.request_code)} · ${escapeHtml(q.material)} · ${formatMoney(q.total_landed)}</option>`
    ).join("");
    if (!available.length) select.innerHTML = '<option value="">No unlinked quotations available</option>';
  } catch (error) {
    select.innerHTML = '<option value="">Could not load quotations</option>';
    showToast(error.message, true);
  }
}

function formatMoney(val) {
  const number = Number(val);
  return currencySymbol() + (Number.isFinite(number) ? number : 0).toLocaleString(currencyLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
}
function filterRecords(records, search, status, fields) {
  const term = String(search || "").trim().toLowerCase();
  return (records || []).filter(record => {
    const matchesText = !term || fields.some(field => String(record[field] ?? "").toLowerCase().includes(term));
    const matchesStatus = !status || String(record.status || "") === status;
    return matchesText && matchesStatus;
  });
}
function supplierServiceCategories(supplier) {
  const services = String(supplier.services || "").toLowerCase();
  const contact = String(supplier.contact || "").toLowerCase();
  const text = services + " " + contact;
  const categories = [];
  if (/panel|switchboard|distribution board|power distribution/.test(text)) categories.push("panels");
  if (/breaker|protection|switchgear|fuse|circuit/.test(text)) categories.push("protection");
  if (/light|led|luminaire|lighting/.test(text)) categories.push("lighting");
  if (/cable|wiring|termination|conductor/.test(text)) categories.push("cables");
  if (/install|commission|maintenance|ground|automation|testing/.test(text)) categories.push("installation");
  if (!categories.length || /electrical (products|accessories|materials)|project supply|distribution/.test(text)) categories.push("supplies");
  return [...new Set(categories)];
}
function supplierMatchesCategory(supplier, category) {
  return !category || supplierServiceCategories(supplier).includes(category);
}
function escapePdfHtml(value) { return String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char])); }
function exportPdf(type) {
  const datasets = {
    requests: { rows: filterRecords(dashboardData.requests, document.getElementById("requestSearch")?.value, document.getElementById("requestStatusFilter")?.value, ["code","material","category","site","status"]), fields: ["code","material","category","quantity","unit","site","required_by","priority","status"] },
    suppliers: { rows: filterRecords(dashboardData.suppliers, document.getElementById("supplierSearch")?.value, document.getElementById("supplierStatusFilter")?.value, ["name","city","contact","email","phone","services","status"]), fields: ["name","city","email","phone","website","address","services","rating","on_time","status"] },
    quotes: { rows: filterRecords(quoteRecords, document.getElementById("quoteSearch")?.value, "", ["supplier","request_code","material","category","note"]), fields: ["supplier","request_code","material","unit_price","freight","tax_rate","lead_days","payment_days","note","created_at"] },
    orders: { rows: filterRecords(dashboardData.orders, document.getElementById("orderSearch")?.value, document.getElementById("orderStatusFilter")?.value, ["code","supplier","material","status"]), fields: ["code","supplier","material","quantity","unit_price","freight","tax","total","required_by","status","decision_note"] }
  };
  const dataset = datasets[type]; if (!dataset) return;
  const popup = window.open("", "_blank"); if (!popup) return showToast("Allow pop-ups to create the PDF report.", true);
  const titles = {requests:"Purchase Requests",suppliers:"Seller Directory",quotes:"Received Quotations",orders:"Purchase Orders"};
  const title = titles[type] || "ProcureAI Report";
  const labels = {code:"Request / PO reference",material:"Material / item",category:"Category",quantity:"Quantity",unit:"Unit",site:"Delivery location / site",required_by:"Required delivery date",priority:"Priority",status:"Status",name:"Supplier name",city:"City",email:"Email address",phone:"Phone number",website:"Website",address:"Business address",services:"Services / capabilities",rating:"Supplier rating",on_time:"On-time delivery (%)",supplier:"Supplier",request_code:"Request reference",unit_price:`Unit price (${workspaceCurrency})`,freight:`Freight / delivery (${workspaceCurrency})`,tax_rate:"Tax rate (%)",lead_days:"Lead time (days)",payment_days:"Payment terms (days)",note:"Commercial notes",created_at:"Date received",tax:`Tax amount (${workspaceCurrency})`,total:`Commercial total (${workspaceCurrency})`,decision_note:"Approval / decision note"};
  const moneyFields = new Set(["unit_price","freight","tax","total"]);
  const dateFields = new Set(["required_by","created_at"]);
  const formatValue = (field,value) => {
    if (value === null || value === undefined || value === "") return "—";
    if (moneyFields.has(field) && Number.isFinite(Number(value))) return formatMoney(value);
    if (field === "on_time" || field === "tax_rate") return Number(value).toLocaleString("en-NG") + "%";
    if (field === "quantity" && Number.isFinite(Number(value))) return Number(value).toLocaleString("en-NG");
    if (dateFields.has(field)) { const parsed = new Date(value); return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString("en-GB",{dateStyle:"medium"}); }
    return String(value);
  };
  const tableHead = dataset.fields.map(field => "<th>"+escapePdfHtml(labels[field] || field)+"</th>").join("");
  const tableRows = dataset.rows.map(row => "<tr>"+dataset.fields.map(field => "<td>"+escapePdfHtml(formatValue(field,row[field]))+"</td>").join("")+"</tr>").join("");
  const generated = new Date().toLocaleString("en-GB",{dateStyle:"medium",timeStyle:"short"});
  const filterSummary = type === "requests" ? (document.getElementById("requestStatusFilter")?.value || "All statuses") : type === "suppliers" ? (document.getElementById("supplierStatusFilter")?.value || "All statuses") : type === "orders" ? (document.getElementById("orderStatusFilter")?.value || "All statuses") : "All matching records";
  const reportHtml = "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>"+escapePdfHtml(title)+" - ProcureAI</title><style>@page{size:A4 landscape;margin:13mm}*{box-sizing:border-box}body{font:10px/1.5 Arial,Helvetica,sans-serif;color:#1d2b3b;margin:0;background:#fff}header{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;border-bottom:2px solid #233d5b;padding:0 0 14px;margin-bottom:16px}.brand{font-size:10px;font-weight:800;letter-spacing:1.5px;color:#315f91;text-transform:uppercase}.brand span{color:#172b4d}h1{font-size:22px;line-height:1.2;margin:7px 0 4px;color:#172b4d}header p{margin:0;color:#68788b;font-size:10px}.meta{min-width:170px;text-align:right;color:#68788b;font-size:9px}.summary{display:flex;gap:10px;margin:0 0 15px}.summary-card{padding:9px 12px;border:1px solid #e1e7ee;border-radius:7px;min-width:130px;background:#f8fafc}.summary-card span{display:block;color:#6c7b8d;font-size:8px;text-transform:uppercase;letter-spacing:.6px;font-weight:bold}.summary-card b{display:block;margin-top:3px;color:#203c5b;font-size:13px}.table-wrap{width:100%;overflow:visible}table{width:100%;border-collapse:collapse;table-layout:auto}thead{display:table-header-group}th{background:#edf3f9;color:#314d6b;text-align:left;font-size:8px;text-transform:uppercase;letter-spacing:.035em;font-weight:700}th,td{border:1px solid #dce4ec;padding:7px 6px;vertical-align:top;overflow-wrap:anywhere;word-break:normal}td{font-size:9px}tbody tr:nth-child(even){background:#f8fafc}tr{break-inside:avoid}.empty{padding:28px;text-align:center;color:#68788b;border:1px dashed #cbd5df;border-radius:8px;margin-top:12px}.report-note{margin-top:13px;padding:10px 12px;border-left:3px solid #d49a35;background:#fff9ed;color:#6d562b;font-size:9px}footer{margin-top:18px;padding-top:9px;border-top:1px solid #dce4ec;color:#778597;font-size:8px;display:flex;justify-content:space-between;gap:12px}@media print{body{-webkit-print-color-adjust:exact;print-color-adjust:exact}}@media(max-width:650px){header{display:block}.meta{text-align:left;margin-top:12px}.summary{flex-wrap:wrap}.table-wrap{overflow-x:auto}table{min-width:760px}}</style></head><body><header><div><div class='brand'>Procure<span>AI</span> · Gestro Global Consult Ltd</div><h1>"+escapePdfHtml(title)+"</h1><p>Structured procurement register · "+escapePdfHtml(filterSummary)+"</p></div><div class='meta'>Generated: "+escapePdfHtml(generated)+"<br>Records included: "+dataset.rows.length+"</div></header><section class='summary'><div class='summary-card'><span>Records in report</span><b>"+dataset.rows.length+"</b></div><div class='summary-card'><span>Report type</span><b>"+escapePdfHtml(title)+"</b></div><div class='summary-card'><span>Applied view</span><b>"+escapePdfHtml(filterSummary)+"</b></div></section>"+(dataset.rows.length?"<div class='table-wrap'><table><thead><tr>"+tableHead+"</tr></thead><tbody>"+tableRows+"</tbody></table></div>":"<div class='empty'>No records match the current filters. Adjust the search or status filter and export again.</div>")+"<div class='report-note'>Confidential procurement information. Confirm technical specifications, quantities, dates and commercial terms against the original records before making commitments.</div><footer><span>ProcureAI · Internal procurement report</span><span>Generated "+escapePdfHtml(generated)+"</span></footer><script>window.onload=function(){window.focus();window.print();};<\/script></body></html>";
  popup.document.open(); popup.document.write(reportHtml); popup.document.close();
}

function renderInvoiceRegister() {
  const body = document.getElementById("allInvoices");
  if (!body) return;
  const search = document.getElementById("invoiceSearch")?.value || "";
  const status = document.getElementById("invoiceStatusFilter")?.value || "";
  const visible = filterRecords(invoiceRecords, search, status, ["invoice_number","order_code","supplier","material","status"]);
  body.innerHTML = visible.map(invoice => `
    <tr>
      <td class="code">${escapeHtml(invoice.invoice_number)}</td>
      <td>${escapeHtml(invoice.order_code)}</td>
      <td class="material">${escapeHtml(invoice.supplier)}</td>
      <td>${escapeHtml(invoice.material)}</td>
      <td>${formatMoney(invoice.total)}</td>
      <td>${escapeHtml(invoice.issue_date)}</td>
      <td>${escapeHtml(invoice.due_date)}</td>
      <td><span class="pill ${invoice.status === "Paid" ? "green" : "amber"}">${escapeHtml(invoice.status)}</span></td>
      <td><button type="button" class="action-btn" data-export-invoice="${invoice.id}"><i class="hgi-stroke hgi-download-01" aria-hidden="true"></i> PDF</button>${invoice.status !== "Paid" ? ` <button type="button" class="action-btn" data-mark-invoice-paid="${invoice.id}">Mark paid</button>` : ""}</td>
    </tr>`).join("") || '<tr><td colspan="9" class="empty-state">No invoices match this view. Generate one from an approved purchase order.</td></tr>';
}
async function loadInvoices({force = false} = {}) {
  const body = document.getElementById("allInvoices");
  if (!body) return;
  const fresh = invoiceRecordsLoaded && Date.now() - invoiceRecordsFetchedAt < 30000;
  if (invoiceRecordsLoaded) renderInvoiceRegister();
  if (fresh && !force) return;
  if (invoiceLoadPromise) return invoiceLoadPromise;
  if (!invoiceRecordsLoaded) body.innerHTML = '<tr><td colspan="9" class="empty-state">Loading invoices…</td></tr>';
  invoiceLoadPromise = (async () => {
    try {
      const response = await apiFetch(`${API}/invoices`);
      const raw = await response.text();
      let data;
      try { data = raw ? JSON.parse(raw) : {}; }
      catch { throw new Error(`Invoice register returned an unexpected server response (HTTP ${response.status}). Please refresh and try again.`); }
      if (!response.ok) throw new Error(data.detail || `Could not load invoices (HTTP ${response.status})`);
      invoiceRecords = data.invoices || [];
      invoiceRecordsLoaded = true;
      invoiceRecordsFetchedAt = Date.now();
      if (currentPage === "invoices") renderInvoiceRegister();
    } catch (error) {
      if (!invoiceRecordsLoaded) body.innerHTML = `<tr><td colspan="9">${escapeHtml(error.message)}</td></tr>`;
    }
  })();
  try { await invoiceLoadPromise; }
  finally { invoiceLoadPromise = null; }
}
function prefetchWorkspaceViews() {
  const prefetch = () => {
    void loadProjects();
    void loadInvoices();
    void loadProjectTrends();
  };
  if ("requestIdleCallback" in window) window.requestIdleCallback(prefetch, {timeout: 1200});
  else window.setTimeout(prefetch, 350);
}
async function createInvoice(orderId) {
  if (!window.confirm("Generate an invoice from this approved purchase order? The invoice will use the approved PO quantities and totals.")) return;
  try {
    const response = await apiFetch(`${API}/orders/${encodeURIComponent(orderId)}/invoice`, {method:"POST"});
    const raw = await response.text();
    let data;
    try { data = raw ? JSON.parse(raw) : {}; }
    catch { throw new Error(`Invoice request returned an unexpected server response (HTTP ${response.status}). Check the invoice register before retrying to avoid duplicates.`); }
    if (!response.ok) throw new Error(data.detail || `Could not create invoice (HTTP ${response.status})`);
    showToast("Invoice " + data.invoice_number + " created");
    invoiceRecordsLoaded = false;
    await fetchDashboard();
    document.querySelector('.nav-item[data-page="invoices"]')?.click();
  } catch (error) { showToast(error.message, true); }
}
async function exportInvoice(invoiceId) {
  const popup = window.open("", "_blank");
  if (!popup) return showToast("Allow pop-ups to create the invoice PDF.", true);
  popup.document.write("<!doctype html><title>Preparing invoice…</title><p style='font:16px Arial;padding:24px'>Preparing invoice PDF…</p>");
  try {
    const response = await apiFetch(`${API}/invoices/${encodeURIComponent(invoiceId)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load invoice");
    const inv = data.invoice, safe = value => escapePdfHtml(value ?? "—");
    const money = value => formatMoney(Number(value || 0));
    const dateText = value => value ? new Date(value + "T00:00:00").toLocaleDateString("en-GB",{day:"2-digit",month:"long",year:"numeric"}) : "—";
    const subtotal = Number(inv.quantity || 0) * Number(inv.unit_price || 0);
    const html = `<!doctype html><html><head><meta charset="utf-8"><title>${safe(inv.invoice_number)} - ProcureAI</title><style>
      @page{size:A4;margin:18mm}*{box-sizing:border-box}body{font:12px Arial,sans-serif;color:#17251f;margin:0}
      header{display:flex;justify-content:space-between;gap:20px;border-bottom:3px solid #203c32;padding-bottom:18px;margin-bottom:22px}
      .brand{font-size:19px;font-weight:800}.brand small{display:block;font-size:9px;color:#64736c;letter-spacing:.12em;margin-top:5px}
      h1{font-size:24px;margin:0 0 8px;text-align:right}.meta{text-align:right;color:#64736c;line-height:1.7}
      .status{display:inline-block;border:1px solid ${inv.invoice_status === "Paid" ? "#27734d" : "#b87916"};color:${inv.invoice_status === "Paid" ? "#27734d" : "#94600d"};padding:6px 10px;font-weight:bold;font-size:10px}
      .parties{display:grid;grid-template-columns:1fr 1fr;gap:25px;margin:24px 0}.party h2{font-size:11px;color:#64736c;text-transform:uppercase;letter-spacing:.08em}.party b{display:block;font-size:14px;margin:7px 0}
      .facts{display:flex;gap:12px;margin:18px 0}.fact{background:#f1f5f2;padding:11px;flex:1}.fact small{display:block;color:#64736c;font-size:9px;text-transform:uppercase;margin-bottom:5px}
      table{width:100%;border-collapse:collapse;margin-top:10px}th{background:#edf2ef;text-align:left;font-size:9px;text-transform:uppercase}th,td{border:1px solid #d9e1dc;padding:11px 8px}td.num,th.num{text-align:right}
      .totals{width:48%;margin:14px 0 0 auto}.totals td{padding:8px}.totals tr:last-child{font-weight:bold;font-size:15px;background:#edf2ef}
      .notice{margin-top:24px;padding:12px;background:#f6f8f6;border:1px solid #dce5df;line-height:1.6}
      footer{border-top:1px solid #d9e1dc;margin-top:36px;padding-top:10px;color:#64736c;font-size:9px}
      @media print{body{-webkit-print-color-adjust:exact;print-color-adjust:exact}}</style></head><body>
      <header><div class="brand">${safe(inv.supplier)}<small>SUPPLIER INVOICE</small></div><div><h1>INVOICE</h1><span class="status">${safe(String(inv.invoice_status).toUpperCase())}</span><div class="meta"><b>${safe(inv.invoice_number)}</b><br>Issue date: ${safe(dateText(inv.issue_date))}<br>Due date: ${safe(dateText(inv.due_date))}</div></div></header>
      <div class="parties"><section class="party"><h2>Bill to</h2><b>${safe(inv.buyer_name)}</b>Procurement / accounts payable<br>${safe(inv.site)}</section><section class="party"><h2>From</h2><b>${safe(inv.supplier)}</b>${safe(inv.supplier_contact)}<br>${safe(inv.supplier_address || inv.supplier_city)}<br>${safe(inv.supplier_email)}<br>${safe(inv.supplier_phone)}</section></div>
      <div class="facts"><div class="fact"><small>Purchase order</small><b>${safe(inv.order_code)}</b></div><div class="fact"><small>Purchase request</small><b>${safe(inv.request_code)}</b></div><div class="fact"><small>Delivery required</small><b>${safe(dateText(inv.required_by))}</b></div></div>
      <h2>Invoice details</h2><table><thead><tr><th>Description</th><th class="num">Quantity</th><th class="num">Unit price</th><th class="num">Amount</th></tr></thead><tbody><tr><td>${safe(inv.material)}<br><small>${safe(inv.category)}</small></td><td class="num">${Number(inv.quantity).toLocaleString()} ${safe(inv.unit)}</td><td class="num">${money(inv.unit_price)}</td><td class="num">${money(subtotal)}</td></tr></tbody></table>
      <table class="totals"><tr><td>Subtotal</td><td class="num">${money(subtotal)}</td></tr><tr><td>Tax</td><td class="num">${money(inv.tax)}</td></tr><tr><td>Freight / delivery</td><td class="num">${money(inv.freight)}</td></tr><tr><td>Total due</td><td class="num">${money(inv.total)}</td></tr></table>
      <div class="notice"><b>Payment terms</b><br>Payment is due by ${safe(dateText(inv.due_date))}. This invoice references approved purchase order ${safe(inv.order_code)}. Please quote the invoice number when making payment.</div>
      <footer>Generated by ProcureAI from the approved purchase order. Verify supplier payment instructions independently before transferring funds.</footer>
      <script>window.onload=function(){window.print();};<\/script></body></html>`;
    popup.document.open(); popup.document.write(html); popup.document.close();
  } catch (error) {
    popup.document.body.innerHTML = "<p style='font:16px Arial;padding:24px'>" + escapePdfHtml(error.message) + "</p>";
    showToast(error.message, true);
  }
}
document.getElementById("invoiceSearch")?.addEventListener("input", () => {
  window.clearTimeout(invoiceSearchTimer);
  invoiceSearchTimer = window.setTimeout(renderInvoiceRegister, 100);
});
document.getElementById("invoiceStatusFilter")?.addEventListener("change", renderInvoiceRegister);
document.addEventListener("click", async event => {
  const create = event.target.closest("[data-create-invoice]");
  if (create) return createInvoice(create.dataset.createInvoice);
  const open = event.target.closest("[data-open-invoice]");
  if (open) return exportInvoice(open.dataset.openInvoice);
  const exportButton = event.target.closest("[data-export-invoice]");
  if (exportButton) return exportInvoice(exportButton.dataset.exportInvoice);
  const paid = event.target.closest("[data-mark-invoice-paid]");
  if (paid) {
    if (!confirm("Mark this invoice as paid?")) return;
    try {
      const response = await apiFetch(`${API}/invoices/${encodeURIComponent(paid.dataset.markInvoicePaid)}/paid`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not update invoice");
      showToast("Invoice marked as paid"); invoiceRecordsLoaded = false; await fetchDashboard(); await loadInvoices({force:true});
    } catch (error) { showToast(error.message, true); }
  }
});


async function sendPurchaseOrderOverview(orderId) {
  const button = document.querySelector(`[data-send-po-overview="${CSS.escape(String(orderId))}"]`);
  if (!window.confirm("Email the purchase-order overview to this seller? The message will clearly state whether the PO is pending approval, approved or rejected.")) return;
  if (button) { button.disabled = true; button.textContent = "Sending overview…"; }
  try {
    const response = await apiFetch(`${API}/orders/${encodeURIComponent(orderId)}/send-overview`, {method:"POST"});
    const raw = await response.text();
    let data;
    try { data = raw ? JSON.parse(raw) : {}; }
    catch { throw new Error(`The email service returned an unreadable response (HTTP ${response.status}). Check the PO record before retrying.`); }
    if (!response.ok) throw new Error(data.detail || "Could not email the PO overview");
    showToast(data.already_sent ? "PO overview was already emailed to " + data.recipient : "PO overview emailed to " + data.recipient);
    await fetchDashboard();
  } catch (error) {
    showToast(error.message, true);
    if (button) { button.disabled = false; button.textContent = "Email PO overview to seller"; }
  }
}

async function exportPurchaseOrder(orderId) {
  const popup = window.open("", "_blank");
  if (!popup) return showToast("Allow pop-ups to export this purchase order.", true);
  popup.document.write("<!doctype html><title>Preparing purchase order…</title><p style='font:16px Arial;padding:24px'>Preparing purchase order PDF…</p>");
  try {
    const response = await apiFetch(`${API}/orders/${encodeURIComponent(orderId)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load purchase order");
    const po = data.order;
    const status = String(po.status || "Pending approval");
    const approved = status.toLowerCase() === "approved";
    const rejected = status.toLowerCase() === "rejected";
    const documentTitle = approved ? "PURCHASE ORDER" : rejected ? "REJECTED — NOT VALID FOR SUPPLY" : "PURCHASE ORDER PROPOSAL";
    const safe = value => escapePdfHtml(value ?? "—");
    const money = value => formatMoney(Number(value || 0));
    const dateText = value => value ? new Date(value).toLocaleDateString("en-GB",{day:"2-digit",month:"long",year:"numeric"}) : "—";
    const subtotal = Number(po.quantity||0)*Number(po.unit_price||0);
    const html = `<!doctype html><html><head><meta charset="utf-8"><title>${safe(po.code)} - ProcureAI</title><style>
    @page{size:A4;margin:17mm}*{box-sizing:border-box}body{font:12px Arial,sans-serif;color:#17251f;margin:0}
    header{display:flex;justify-content:space-between;gap:24px;align-items:flex-start;border-bottom:3px solid #203c32;padding-bottom:18px;margin-bottom:22px}
    .brand{font-size:20px;font-weight:800}.brand small{display:block;font-size:9px;color:#64736c;letter-spacing:.14em;margin-top:5px}
    h1{font-size:22px;margin:0 0 8px;text-align:right}.status{font-size:10px;font-weight:800;letter-spacing:.08em;padding:7px 10px;border:1px solid ${approved?"#27734d":rejected?"#a33":"#b87916"};color:${approved?"#27734d":rejected?"#a33":"#94600d"};display:inline-block}
    .meta{text-align:right;color:#64736c;font-size:11px;line-height:1.7;margin-top:8px}.notice{border:1px solid ${approved?"#cbd5cf":"#e7c98e"};background:${approved?"#f4f8f5":"#fff9eb"};padding:11px 13px;margin:0 0 20px;font-size:11px;line-height:1.5}
    h2{font-size:13px;margin:0 0 9px;color:#203c32;text-transform:uppercase;letter-spacing:.06em}.parties{display:grid;grid-template-columns:1fr 1fr;gap:26px;margin-bottom:22px}.party{line-height:1.65}.party b{display:block;font-size:13px;margin-bottom:3px}
    .facts{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:18px 0 22px}.fact{background:#f4f7f5;padding:10px}.fact small{display:block;color:#64736c;font-size:9px;text-transform:uppercase;margin-bottom:5px}.fact b{font-size:11px}
    table{width:100%;border-collapse:collapse;margin-top:8px}th{background:#edf2ef;text-align:left;font-size:9px;text-transform:uppercase}th,td{border:1px solid #d9e1dc;padding:10px 8px;vertical-align:top}td.num,th.num{text-align:right}
    .totals{width:48%;margin:14px 0 0 auto}.totals td{padding:7px 9px}.totals tr:last-child{font-weight:800;font-size:14px;background:#edf2ef}
    .terms{margin-top:24px;font-size:11px;line-height:1.6}.terms p{margin:5px 0;color:#43534b}.signatures{display:grid;grid-template-columns:1fr 1fr;gap:45px;margin-top:48px}.signature{border-top:1px solid #87958e;padding-top:8px;color:#64736c;font-size:10px}
    footer{border-top:1px solid #d9e1dc;margin-top:28px;padding-top:9px;color:#64736c;font-size:9px;line-height:1.5}@media print{body{-webkit-print-color-adjust:exact;print-color-adjust:exact}}</style></head><body>
    <header><div class="brand">GESTRO GLOBAL CONSULT LTD<small>PROCUREMENT & INDUSTRIAL OPERATIONS</small></div><div><h1>${documentTitle}</h1><div style="text-align:right"><span class="status">${safe(status.toUpperCase())}</span></div><div class="meta"><b>${safe(po.code)}</b><br>Created: ${safe(dateText(po.created_at))}<br>Required by: ${safe(dateText(po.required_by))}</div></div></header>
    ${!approved ? `<div class="notice"><b>${rejected?"REJECTED DOCUMENT":"DRAFT — PENDING INTERNAL APPROVAL"}</b><br>${rejected?"This order has been rejected and is not valid for supply.":"This is an internal purchase-order proposal only. It is not an approved purchase order, award notice, authority to supply, or commitment to pay. Do not commence work or dispatch goods."}</div>` : '<div class="notice"><b>APPROVED PURCHASE ORDER</b><br>This purchase order has been approved internally. Supplier acceptance and applicable contract terms remain subject to the organisation’s procurement process.</div>'}
    <div class="parties"><section><h2>Supplier</h2><div class="party"><b>${safe(po.supplier)}</b>${safe(po.supplier_contact)}<br>${safe(po.supplier_address || po.supplier_city)}<br>${safe(po.supplier_email)}<br>${safe(po.supplier_phone)}</div></section><section><h2>Deliver to / Requesting site</h2><div class="party"><b>Gestro Global Consult Ltd</b>${safe(po.site)}<br>Required delivery: ${safe(dateText(po.required_by))}<br>Priority: ${safe(po.priority)}</div></section></div>
    <div class="facts"><div class="fact"><small>Purchase request</small><b>${safe(po.request_code)}</b></div><div class="fact"><small>Material / equipment</small><b>${safe(po.material)}</b></div><div class="fact"><small>Category</small><b>${safe(po.category)}</b></div></div>
    <h2>Order details</h2><table><thead><tr><th>Description</th><th class="num">Quantity</th><th class="num">Unit price</th><th class="num">Line subtotal</th></tr></thead><tbody><tr><td>${safe(po.material)}<br><small>${safe(po.request_code)} · ${safe(po.site)}</small></td><td class="num">${Number(po.quantity||0).toLocaleString()} ${safe(po.unit)}</td><td class="num">${money(po.unit_price)}</td><td class="num">${money(subtotal)}</td></tr></tbody></table>
    <table class="totals"><tbody><tr><td>Subtotal</td><td class="num">${money(subtotal)}</td></tr><tr><td>Tax (${safe(po.tax_rate ?? "—")}%)</td><td class="num">${money(po.tax)}</td></tr><tr><td>Freight / delivery</td><td class="num">${money(po.freight)}</td></tr><tr><td>Commercial total</td><td class="num">${money(po.total)}</td></tr></tbody></table>
    <div class="terms"><h2>Delivery & payment terms</h2><p><b>Delivery lead time:</b> ${safe(po.lead_days)} days</p><p><b>Payment terms:</b> Net ${safe(po.payment_days)} days</p><p><b>Supplier quotation note:</b> ${safe(po.quotation_note)}</p><p><b>Internal decision note:</b> ${safe(po.decision_note)}</p></div>
    ${approved ? '<div class="signatures"><div class="signature">Authorised by · Gestro Global Consult Ltd</div><div class="signature">Supplier acknowledgement · Name / Signature / Date</div></div>' : '<div class="signatures"><div class="signature">Prepared by · Procurement team</div><div class="signature">Reviewed / approved by · Authorised officer</div></div>'}
    <footer>ProcureAI · Confidential procurement document · Generated ${safe(new Date().toLocaleString())}. Verify quantities, specifications, delivery arrangements and commercial terms before approval.</footer><script>window.onload=function(){window.focus();window.print();};<\/script></body></html>`;
    popup.document.open(); popup.document.write(html); popup.document.close();
  } catch (error) { popup.close(); showToast(error.message || "Could not export purchase order.", true); }
}
async function openPurchaseRequestDetails(requestId) {
  const modal = document.getElementById("requestDetailModal");
  const content = document.getElementById("requestDetailContent");
  const title = document.getElementById("requestDetailTitle");
  if (!modal || !content) return;
  content.innerHTML = '<div class="request-detail-loading">Loading purchase request…</div>';
  title.textContent = "Purchase request details";
  modal.classList.add("open");
  try {
    const response = await apiFetch(`${API}/requests/${encodeURIComponent(requestId)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load purchase request");
    const r = data.request;
    const rfqResponse = await apiFetch(`${API}/rfq/request/${encodeURIComponent(requestId)}`);
    const rfqData = rfqResponse.ok ? await rfqResponse.json() : {invites:[],quotes:[],summary:{quotation_count:0}};
    const rfqSummary = rfqData.summary || {};
    const inviteRows = (rfqData.invites || []).map(invite => {
      const tone = invite.status === "submitted" ? "green" : invite.status === "failed" ? "red" : invite.status === "sent" ? "blue" : "gray";
      const label = invite.status === "submitted" ? "Quotation received" : invite.status === "failed" ? "Email failed" : invite.status === "sent" ? "Awaiting response" : invite.status;
      return `<div class="rfq-supplier-row"><div><b>${escapeHtml(invite.supplier_name)}</b><small>${escapeHtml(invite.recipient || "No email recorded")}</small>${invite.error ? `<small class="rfq-error">${escapeHtml(invite.error)}</small>` : ""}</div><span class="pill ${tone}">${escapeHtml(label)}</span></div>`;
    }).join("");
    title.textContent = r.code || "Purchase request details";
    const displayDate = value => {
      if (!value) return "Not recorded";
      const parsed = new Date(value);
      return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"});
    };
    const detailSections = [
      {title:"Request overview",description:"The item and classification being procured.",fields:[
        ["Request reference",r.code],["Material / item",r.material],["Category",r.category],["Quantity",`${Number(r.quantity).toLocaleString()} ${r.unit || ""}`]
      ]},
      {title:"Project & delivery",description:"Where and when the requirement is needed.",fields:[
        ["Project workspace",r.project_title || "Project details unavailable"],["Delivery location / site",r.site],["Required delivery date",displayDate(r.required_by)]
      ]},
      {title:"Request tracking",description:"Current workflow state and record history.",fields:[
        ["Current status",r.status],["Priority",r.priority],["Date created",displayDate(r.created_at)]
      ]}
    ];
    const statusClass = String(r.status || "").toLowerCase() === "open" ? "blue" : "green";
    content.innerHTML = `
      <div class="request-detail-hero">
        <div class="request-detail-title-block"><span class="eyebrow">PURCHASE REQUEST · ${escapeHtml(r.code || "UNREFERENCED")}</span><h3>${escapeHtml(r.material || "Untitled request")}</h3><p>${escapeHtml(r.project_title || "Unassigned project")} <span aria-hidden="true">·</span> ${escapeHtml(r.site || "Site not provided")}</p></div>
        <span class="pill ${statusClass}">${escapeHtml(r.status || "Unknown")}</span>
      </div>
      ${detailSections.map(section=>`
        <section class="request-detail-section" aria-label="${escapeHtml(section.title)}">
          <div class="request-detail-section-heading"><h4>${escapeHtml(section.title)}</h4><p>${escapeHtml(section.description)}</p></div>
          <div class="request-detail-grid">${section.fields.map(([label,value])=>`<div class="request-detail-field"><span>${escapeHtml(label)}</span><b>${escapeHtml(value ?? "Not provided")}</b></div>`).join("")}</div>
        </section>`).join("")}
      <section class="request-detail-section" aria-label="Additional information">
        <div class="request-detail-section-heading"><h4>Additional information & technical specifications</h4><p>Technical requirements and instructions supplied with this request.</p></div>
        <p class="request-detail-additional">${r.additional_information ? escapeHtml(r.additional_information) : "No additional information provided."}</p>
      </section>
      <div class="request-detail-actions"><button type="button" class="btn btn-ghost" data-close>Close details</button><button type="button" class="btn btn-secondary" data-add-quote="${escapeHtml(r.id)}"><i class="hgi-stroke hgi-plus" aria-hidden="true"></i> Add manual quotation (fallback)</button><button type="button" class="btn btn-primary" data-open-quotes>View quotations (${Number(rfqSummary.quotation_count || 0)})</button></div>
      <section class="request-detail-section rfq-tracking-section" aria-label="Supplier quotation collection">
        <div class="request-detail-section-heading"><h4>Supplier RFQ & quotation tracking</h4><p>Invitations go to eligible active or verified suppliers. Each receives a unique, expiring submission link.</p></div>
        <div class="rfq-summary-grid"><div><b>${Number(rfqSummary.invited || 0)}</b><span>Invited</span></div><div><b>${Number(rfqSummary.sent || 0)}</b><span>Awaiting response</span></div><div><b>${Number(rfqSummary.quotation_count || 0)}</b><span>Quotations saved</span></div><div><b>${Number(rfqSummary.failed || 0)}</b><span>Failed emails</span></div></div>
        ${inviteRows ? `<div class="rfq-supplier-list">${inviteRows}</div>` : '<p class="request-detail-additional">No supplier invitations recorded yet. Invite eligible suppliers below.</p>'}
        <div class="rfq-tracking-actions"><button type="button" class="btn btn-secondary" data-dispatch-rfq="${escapeHtml(r.id)}">${Number(rfqSummary.invited || 0) ? "Invite additional suppliers / retry failed" : "Send RFQ to eligible suppliers"}</button><span>Already invited suppliers and suppliers who have submitted are not sent duplicate invitations.</span></div>
      </section>
      <div class="request-detail-note"><span class="request-note-icon" aria-hidden="true">i</span><div><b>Manual quotation entry remains available</b><p>Use this fallback for WhatsApp, telephone or other offline supplier responses. The same supplier cannot be recorded twice against this request.</p></div></div>
      `;
    content.querySelector("[data-close]")?.addEventListener("click", () => modal.classList.remove("open"));
  } catch (error) {
    content.innerHTML = `<div class="request-detail-error"><b>Request details unavailable</b><p>${escapeHtml(error.message)}</p></div>`;
  }
}

function openSupplierPerformanceDetails(supplierId) {
  const modal = document.getElementById("supplierPerformanceModal");
  const content = document.getElementById("supplierPerformanceContent");
  const title = document.getElementById("supplierPerformanceTitle");
  const supplier = (dashboardData.suppliers || []).find(item => Number(item.id) === Number(supplierId));
  if (!modal || !content) return;
  if (!supplier) {
    showToast("Supplier record could not be found. Refresh the dashboard and try again.", true);
    return;
  }

  const relatedQuotes = (quoteRecords || [])
    .filter(quote => Number(quote.supplier_id) === Number(supplier.id))
    .sort((a, b) => Number(b.id || 0) - Number(a.id || 0));
  const linkedOrders = relatedQuotes.filter(quote =>
    quote.has_purchase_order === true || Number(quote.has_purchase_order) === 1
  );
  const rating = Number(supplier.rating || 0);
  const onTime = Number(supplier.on_time || 0);
  const supplierWebsite = /^https?:\/\//i.test(String(supplier.website || "")) ? String(supplier.website) : "";
  const displayValue = value => value === null || value === undefined || String(value).trim() === "" ? "Not recorded" : String(value);
  const activityDate = value => {
    if (!value) return "Date not recorded";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleDateString(undefined, {day:"numeric",month:"short",year:"numeric"});
  };

  title.textContent = supplier.name || "Supplier performance";
  content.innerHTML = `
    <section class="supplier-performance-hero">
      <div class="supplier-performance-identity">
        <div class="supplier-performance-logo">${escapeHtml(String(supplier.name || "S").slice(0, 2).toUpperCase())}</div>
        <div><span class="eyebrow">SUPPLIER RECORD</span><h3>${escapeHtml(supplier.name || "Unnamed supplier")}</h3><p>${escapeHtml(supplier.city || "Location not recorded")} · <span class="pill ${String(supplier.status || "").toLowerCase() === "verified" ? "green" : "gray"}">${escapeHtml(supplier.status || "Status not recorded")}</span>${supplier.is_demo ? ' <span class="pill amber">DEMO DATA</span>' : ""}</p></div>
      </div>
      <button type="button" class="btn btn-secondary" data-edit-seller="${escapeHtml(supplier.id)}">Edit supplier record</button>
    </section>

    <section class="supplier-performance-metrics" aria-label="Supplier performance summary">
      <div><span>Recorded rating</span><strong>${rating > 0 ? "★ " + rating.toFixed(1) + " / 5" : "Not rated"}</strong><small>Supplier record score</small></div>
      <div><span>On-time delivery</span><strong>${onTime > 0 ? onTime.toFixed(0) + "%" : "Not recorded"}</strong><small>Saved delivery-performance figure</small></div>
      <div><span>Quotations received</span><strong>${relatedQuotes.length}</strong><small>Linked quotation records</small></div>
      <div><span>Purchase orders</span><strong>${linkedOrders.length}</strong><small>Quotations linked to a PO</small></div>
    </section>

    <div class="supplier-performance-columns">
      <section class="supplier-performance-section">
        <div class="supplier-performance-section-heading"><span class="eyebrow">SUPPLIER PROFILE</span><h4>Contact & capability</h4></div>
        <dl class="supplier-performance-details">
          <div><dt>Contact person / notes</dt><dd>${escapeHtml(displayValue(supplier.contact))}</dd></div>
          <div><dt>Email</dt><dd>${escapeHtml(displayValue(supplier.email))}</dd></div>
          <div><dt>Phone / WhatsApp</dt><dd>${escapeHtml(displayValue(supplier.phone))}</dd></div>
          <div><dt>Business address</dt><dd>${escapeHtml(displayValue(supplier.address))}</dd></div>
          <div><dt>Website</dt><dd>${supplierWebsite ? '<a href="' + escapeHtml(supplierWebsite) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(supplierWebsite) + '</a>' : "Not recorded"}</dd></div>
          <div><dt>Services / parts supplied</dt><dd>${escapeHtml(displayValue(supplier.services))}</dd></div>
        </dl>
      </section>
      <section class="supplier-performance-section">
        <div class="supplier-performance-section-heading"><span class="eyebrow">PROCUREMENT ACTIVITY</span><h4>Recent quotations</h4></div>
        ${relatedQuotes.length ? `<div class="supplier-performance-activity">${relatedQuotes.slice(0, 5).map(quote => `
          <div class="supplier-performance-activity-row">
            <div><b>${escapeHtml(quote.material || "Quotation")}</b><small>${escapeHtml(quote.request_code || "Request reference unavailable")} · ${escapeHtml(activityDate(quote.created_at))}</small></div>
            <div class="supplier-performance-activity-value"><strong>${formatMoney(quote.unit_price)}</strong><small>${quote.has_purchase_order ? '<span class="pill green">PO linked</span>' : '<span class="pill gray">Not awarded</span>'}</small></div>
          </div>`).join("")}</div>` : '<p class="supplier-performance-empty">No quotations have been recorded for this supplier yet. Supplier performance will become more informative as quotations and purchase orders are captured.</p>'}
        <p class="supplier-performance-footnote">Rating and on-time delivery are the figures saved on this supplier record. Quotation and purchase-order counts are calculated from linked procurement records.</p>
      </section>
    </div>
  `;
  modal.classList.add("open");
}

document.getElementById("requestDetailContent")?.addEventListener("click", async event => {
  const dispatch = event.target.closest("[data-dispatch-rfq]");
  if (dispatch) {
    dispatch.disabled = true; dispatch.textContent = "Sending invitations…";
    try {
      const response = await apiFetch(`${API}/rfq/dispatch/${encodeURIComponent(dispatch.dataset.dispatchRfq)}?retry_failed=true`, {method:"POST"});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not send supplier invitations");
      showToast(`RFQs sent to ${Number(result.sent_count || 0)} supplier(s); ${Number(result.failed_count || 0)} email(s) failed.`, Number(result.failed_count || 0) > 0);
      await fetchDashboard(); await openPurchaseRequestDetails(dispatch.dataset.dispatchRfq);
    } catch (error) { showToast(error.message, true); dispatch.disabled = false; dispatch.textContent = "Retry supplier invitations"; }
    return;
  }
  const addQuote = event.target.closest("[data-add-quote]");
  if (addQuote) {
    const requestId = addQuote.dataset.addQuote;
    document.getElementById("requestDetailModal")?.classList.remove("open");
    document.querySelector('[data-modal="quoteModal"]')?.click();
    requestAnimationFrame(() => {
      const requestSelect = document.getElementById("quoteRequest");
      if (requestSelect) requestSelect.value = String(requestId);
      document.getElementById("quoteSourceMessage")?.focus();
    });
    return;
  }
  if (!event.target.closest("[data-open-quotes]")) return;
  const availableQuotes = (rfqData.quotes || []).filter(quote => quote && quote.quote_id);
  if (availableQuotes.length === 0) {
    showToast("No quotations have been received for this purchase request yet.", true);
    return;
  }
  document.getElementById("requestDetailModal")?.classList.remove("open");
  if (availableQuotes.length === 1) {
    window.openQuote(availableQuotes[0].quote_id);
    return;
  }
  // Keep the quotation register focused on this request instead of making
  // the buyer search through quotations belonging to unrelated requests.
  const quoteSearch = document.getElementById("quoteSearch");
  if (quoteSearch) {
    quoteSearch.value = r.code || "";
    quoteSearch.dispatchEvent(new Event("input", {bubbles:true}));
  }
  document.querySelector('.nav-item[data-page="quotes"]')?.click();
});
document.getElementById("allRequests")?.addEventListener("click", async event => {
  const dispatch = event.target.closest("[data-dispatch-rfq]");
  if (dispatch) {
    dispatch.disabled = true;
    try {
      const response = await apiFetch(`${API}/rfq/dispatch/${encodeURIComponent(dispatch.dataset.dispatchRfq)}?retry_failed=true`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not send supplier invitations");
      showToast(`RFQs sent to ${data.sent_count || 0} supplier(s); ${data.failed_count || 0} email(s) failed.`, Number(data.failed_count || 0)>0);
      await fetchDashboard();
    } catch (error) { showToast(error.message, true); dispatch.disabled = false; }
    return;
  }
  const retry = event.target.closest("[data-retry-rfq]");
  if (retry) {
    retry.disabled = true;
    try {
      const response = await apiFetch(`${API}/rfq/dispatch/${retry.dataset.retryRfq}?retry_failed=true`, {method:"POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not retry RFQ dispatch");
      showToast(`RFQs sent to ${data.sent_count || 0} supplier(s); ${data.failed_count || 0} email(s) still failed.`, Number(data.failed_count || 0)>0);
      await fetchDashboard();
    } catch (error) { showToast(error.message, true); retry.disabled = false; }
    return;
  }
});
function renderDashboard() {
  const { metrics, requests, suppliers, orders, recent_quotes } = dashboardData;
  // Metrics
  if (currentPage === "overview") {
  const updateMetric = (id, value) => {
    const node = document.getElementById(id);
    const nextValue = String(value);
    if (node.textContent !== nextValue) {
      node.textContent = nextValue;
      if (!window.matchMedia("(max-width: 800px), (prefers-reduced-motion: reduce)").matches) node.classList.add("metric-value-pop");
    }
  };
  updateMetric("mRequests", metrics.open_requests);
  updateMetric("mSuppliers", metrics.suppliers);
  updateMetric("mApprovals", metrics.pending_approvals);
  updateMetric("mSpend", formatMoney(metrics.approved_spend));
  document.getElementById("requestCount").textContent = metrics.open_requests;
  document.getElementById("approvalCount").textContent = metrics.pending_approvals;
  // Recent Requests
  const reqBody = document.getElementById("recentRequests");
  reqBody.innerHTML = requests.slice(0, 5).map(r => `
    <tr class="request-record-row" data-open-request="${escapeHtml(r.id)}" tabindex="0" aria-label="Open purchase request ${escapeHtml(r.code)} details" title="Select to view request details">
      <td class="code">${escapeHtml(r.code)}</td>
      <td class="material"><strong>${escapeHtml(r.material || "Item description not provided")}</strong><small class="item-context">${escapeHtml([r.category, r.site].filter(Boolean).join(" · "))}</small></td>
      <td>${Number(r.quantity).toLocaleString()} ${escapeHtml(r.unit || "")}</td>
      <td>${r.required_by}</td>
      <td><span class="pill ${r.priority === 'Urgent' ? 'red' : 'gray'}">${r.priority}</span></td>
      <td><span class="pill ${r.status === 'Open' ? 'blue' : 'green'}">${r.status}</span></td>
    </tr>
  `).join("");
  }
  // All Requests
  if (currentPage === "requests") {
  const filteredRequests = filterRecords(requests, document.getElementById("requestSearch")?.value, document.getElementById("requestStatusFilter")?.value, ["code","material","category","site","status"]);
  const requestPage = paginateRegister("requests", filteredRequests);
  const visibleRequests = requestPage.items;
  document.getElementById("allRequests").innerHTML = visibleRequests.map(r => `
    <tr class="request-record-row" data-open-request="${escapeHtml(r.id)}" tabindex="0" aria-label="Open purchase request ${escapeHtml(r.code)} details" title="Select to view request details">
      <td class="code">${escapeHtml(r.code)}</td>
      <td class="material"><strong>${escapeHtml(r.material || "Item description not provided")}</strong><small class="item-context">${escapeHtml(r.category || "Category not specified")}</small></td>
      <td>${escapeHtml(r.category || "—")}</td>
      <td>${Number(r.quantity).toLocaleString()} ${escapeHtml(r.unit || "")}</td>
      <td>${r.site}</td>
      <td>${r.required_by}</td>
      <td><span class="pill ${r.priority === 'Urgent' ? 'red' : 'gray'}">${r.priority}</span></td>
      <td><span class="pill ${r.status === 'Open' ? 'blue' : 'green'}">${escapeHtml(r.status)}</span></td>
      <td>${(() => { const q=(dashboardData.rfqStatus||{})[String(r.id)]||{}; const n=Number(q.quote_count||0), sent=Number(q.sent_count||0), failed=Number(q.failed_count||0); return n>0 ? '<span class="pill green">'+n+' quotation'+(n===1?'':'s')+' received</span>' : sent>0 ? '<span class="pill blue">RFQ sent · '+sent+'</span>' : failed>0 ? '<span class="pill red">RFQ email failed</span>' : '<span class="pill gray">No quotation yet</span>'; })()}</td>
      <td class="request-row-actions"><button type="button" class="action-btn" data-dispatch-rfq="${r.id}">Invite suppliers</button>${Number(((dashboardData.rfqStatus||{})[String(r.id)]||{}).failed_count||0)>0 ? `<button type="button" class="action-btn" data-retry-rfq="${r.id}">Retry failed RFQs</button>` : ""}<button type="button" class="action-btn reject" data-delete-request="${r.id}" data-request-code="${escapeHtml(r.code)}">Delete</button></td>
    </tr>
  `).join("") + registerMoreRow("requests", requestPage.remaining, 10);
  }
  // Suppliers
  if (currentPage === "overview") {
  document.getElementById("topSuppliers").innerHTML = suppliers.slice(0, 4).map(s => `
    <div class="supplier-row" data-open-supplier="${escapeHtml(s.id)}" tabindex="0" role="button" aria-label="View performance details for ${escapeHtml(s.name)}" title="Select to view supplier performance">
      <div class="supplier-logo">${escapeHtml(s.name.substring(0,2).toUpperCase())}</div>
      <div class="supplier-info">
        <b>${escapeHtml(s.name)} ${s.is_demo ? '<span class="pill amber">DEMO</span>' : ''}</b>
        <small>${escapeHtml(s.city)} · ${Number(s.on_time || 0) > 0 ? Number(s.on_time).toFixed(0) + "% on-time" : "No delivery history recorded"}</small>
      </div>
      <div class="rating">${Number(s.rating || 0) > 0 ? "★ " + Number(s.rating).toFixed(1) : "Not rated"}</div>
    </div>
  `).join("");
  }
  if (currentPage === "suppliers") {
  const selectedSupplierCategory = document.getElementById("supplierCategoryFilter")?.value || "";
  const filteredSuppliers = filterRecords(suppliers, document.getElementById("supplierSearch")?.value, document.getElementById("supplierStatusFilter")?.value, ["name","city","contact","email","phone","services","status"])
    .filter(s => supplierMatchesCategory(s, selectedSupplierCategory));
  const supplierPage = paginateRegister("suppliers", filteredSuppliers);
  const visibleSuppliers = supplierPage.items;
  document.getElementById("supplierCards").innerHTML = visibleSuppliers.map(s => `
    <div class="supplier-card">
      <div class="supplier-card-top">
        <div class="supplier-logo">${escapeHtml(s.name.substring(0,2).toUpperCase())}</div>
        <span class="rating">${Number(s.rating || 0) > 0 ? "★ " + Number(s.rating).toFixed(1) : "Not rated"}</span>
      </div>
      <h3>${escapeHtml(s.name)} ${s.is_demo ? '<span class="pill amber">DEMO DATA</span>' : ''}</h3>
      <p>${escapeHtml(s.city)} · ${escapeHtml(s.phone || s.email || s.contact || "No contact supplied")}</p>
      <p class="supplier-capabilities">${escapeHtml(s.services || "Services not yet listed")}</p>
      <p class="supplier-capabilities">${escapeHtml([s.email,s.website,s.address].filter(Boolean).join(" · "))}</p>
      ${s.contact ? `<p class="supplier-source-note"><b>Source / verification note:</b> ${escapeHtml(s.contact)}</p>` : ""}
      <div class="supplier-stats">
        <div><b>${Number(s.on_time || 0) > 0 ? Number(s.on_time).toFixed(0) + "%" : "No history"}</b><small>On-time</small></div>
        <div><b>${escapeHtml(s.status)}</b><small>Status</small></div>
      </div>
      <div class="supplier-card-actions"><button type="button" class="action-btn edit-seller-btn" data-edit-seller="${s.id}" aria-label="Edit ${escapeHtml(s.name)}" title="Edit seller"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L8 18l-4 1 1-4Z"/></svg><span>Edit details</span></button><button type="button" class="action-btn reject" data-delete-seller="${s.id}" aria-label="Delete ${escapeHtml(s.name)}"><span>Delete seller</span></button></div>
    </div>
  `).join("") + registerMoreCards("suppliers", supplierPage.remaining);
  }
  // Recent Quotes
  if (currentPage === "overview") {
  document.getElementById("recentQuotes").innerHTML = recent_quotes.slice(0, 5).map(q => `
    <div class="quote-item" role="button" tabindex="0" data-open-quote="${q.id}">
      <div>
        <b>${q.supplier} ${q.is_demo ? '<span class="pill amber">DEMO</span>' : ''}</b>
        <small>${q.material} (${q.request_code})</small>
      </div>
      <div class="quote-price">${formatMoney(q.unit_price)}</div>
    </div>
  `).join("");
  }
  // All Quotes Table
  if (currentPage === "quotes") {
  const filteredQuotes = filterRecords(quoteRecords, document.getElementById("quoteSearch")?.value, "", ["supplier","request_code","material","category","note"]);
  const quotePage = paginateRegister("quotes", filteredQuotes);
  const visibleQuotes = quotePage.items;
  document.getElementById("allQuotes").innerHTML = visibleQuotes.map(q => `
    <tr class="quote-record-row" data-open-quote="${escapeHtml(q.id)}" tabindex="0" aria-label="Open quotation details for ${escapeHtml(q.supplier)} · ${escapeHtml(q.request_code)}" title="Select to view full quotation details">
      <td class="material">${q.supplier}</td>
      <td class="code">${q.request_code}</td>
      <td class="material"><strong>${escapeHtml(q.material || "Item description not provided")}</strong><small class="item-context">${escapeHtml(q.category || "Category not specified")}</small></td>
      <td>${formatMoney(q.unit_price)}</td>
      <td>${formatMoney(q.freight)}</td>
      <td>${q.lead_days} days</td>
      <td>Net ${q.payment_days}</td>
      <td class="quote-actions">
        ${q.has_purchase_order ? '<span class="pill gray">PO linked · locked</span>' : `<button type="button" class="icon-action" data-edit-quote="${q.id}" aria-label="Edit quotation ${q.id}" title="Edit quotation"><i class="hgi-stroke hgi-edit-01" aria-hidden="true"></i></button><button type="button" class="action-btn reject" data-delete-quote="${q.id}">Delete</button>`}</td>
    </tr>
  `).join("") + registerMoreRow("quotes", quotePage.remaining, 8);
  }
  // Orders Table
  if (currentPage === "orders") {
  const filteredOrders = filterRecords(orders, document.getElementById("orderSearch")?.value, document.getElementById("orderStatusFilter")?.value, ["code","supplier","material","status"]);
  const orderPage = paginateRegister("orders", filteredOrders);
  const visibleOrders = orderPage.items;
  document.getElementById("allOrders").innerHTML = visibleOrders.map(o => `
    <tr>
      <td class="code">${o.code}</td>
      <td class="material">${o.supplier}</td>
      <td class="material"><strong>${escapeHtml(o.material || "Item description not provided")}</strong><small class="item-context">${Number(o.quantity || 0).toLocaleString()} ${escapeHtml(o.unit || "units")} ordered</small></td>
      <td>${formatMoney(o.total)}</td>
      <td>${o.required_by}</td>
      <td><span class="pill ${o.status === 'Approved' ? 'green' : (o.status === 'Rejected' ? 'red' : 'amber')}">${o.status}</span></td>
      <td>
        ${o.po_overview_sent ? '<span class="pill green">Overview emailed</span>' : `<button type="button" class="action-btn" data-send-po-overview="${o.id}">Email PO overview to seller</button>`}
        <button type="button" class="action-btn" data-export-po="${o.id}"><i class="hgi-stroke hgi-download-01" aria-hidden="true"></i> Export PDF</button>
        ${o.status === 'Approved' ? (invoiceRecords.find(i => Number(i.order_id) === Number(o.id)) ? `<button type="button" class="action-btn" data-open-invoice="${invoiceRecords.find(i => Number(i.order_id) === Number(o.id)).id}">View invoice</button>` : `<button type="button" class="action-btn" data-create-invoice="${o.id}"><i class="hgi-stroke hgi-plus" aria-hidden="true"></i> Create invoice</button>`) : ''}
        ${o.status === 'Pending approval' ? `
          <button class="action-btn" onclick="decideOrder(${o.id}, 'approve')">Approve</button>
          <button class="action-btn reject" onclick="decideOrder(${o.id}, 'reject')">Reject</button>
        ` : ''}
      </td>
    </tr>
  `).join("") + registerMoreRow("orders", orderPage.remaining, 7);
  }
  // Populate analysis dropdown only when the overview is visible.
  if (currentPage === "overview") {
  const analysisSelect = document.getElementById("analysisRequest");
  if (analysisSelect.options.length === 0) {
    analysisSelect.innerHTML = requests.filter(r => r.status === "Open").map(r =>
      `<option value="${r.id}">${r.code} - ${r.material}</option>`
    ).join("");
  }
  }

}
document.addEventListener("click", async event => {
  const moreRecords = event.target.closest("[data-register-more]");
  if (moreRecords) {
    const type = moreRecords.dataset.registerMore;
    if (Object.prototype.hasOwnProperty.call(registerPageState, type)) {
      registerPageState[type] += 1;
      renderDashboard();
    }
    return;
  }
  const supplierPerformanceRow = event.target.closest("[data-open-supplier]");
  if (supplierPerformanceRow && !event.target.closest("button,a,input,select,textarea")) {
    openSupplierPerformanceDetails(supplierPerformanceRow.dataset.openSupplier);
    return;
  }
  const requestRecordRow = event.target.closest("tr[data-open-request]");
  if (requestRecordRow && !event.target.closest("button,a,input,select,textarea")) {
    openPurchaseRequestDetails(requestRecordRow.dataset.openRequest);
    return;
  }
  const unlinkButton = event.target.closest("[data-unlink-project-quote]");
  if (unlinkButton && activeProjectId) {
    if (!confirm("Unlink this quotation from the project? The quotation itself will remain unchanged.")) return;
    try {
      const response = await apiFetch(`${API}/projects/${encodeURIComponent(activeProjectId)}/quotations/${unlinkButton.dataset.unlinkProjectQuote}`, {method:"DELETE"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Could not unlink quotation");
      renderProjectWorkspace(data.project);
      showToast("Quotation unlinked from project");
    } catch (error) { showToast(error.message, true); }
    return;
  }
  const deleteSellerButton = event.target.closest("[data-delete-seller]");
  if (deleteSellerButton) {
    const seller = (dashboardData.suppliers || []).find(item => Number(item.id) === Number(deleteSellerButton.dataset.deleteSeller));
    if (!seller) return showToast("Seller record could not be found. Refresh and try again.", true);
    if (!confirm("Delete seller " + seller.name + "? This is only allowed when no quotations or purchase orders are linked. This action cannot be undone.")) return;
    try {
      const response = await apiFetch(API + "/suppliers/" + encodeURIComponent(seller.id), {method:"DELETE"});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not delete seller");
      showToast("Seller " + result.deleted_supplier + " deleted");
      await fetchDashboard();
    } catch (error) { showToast(error.message, true); }
    return;
  }
  const editButton = event.target.closest("[data-edit-seller]");
  if (!editButton) return;
  const seller = (dashboardData.suppliers || []).find(item => Number(item.id) === Number(editButton.dataset.editSeller));
  if (!seller) return showToast("Seller record could not be found. Refresh and try again.", true);
  const form = document.getElementById("supplierForm");
  form.reset();
  ["name","city","contact","email","phone","website","address","services","rating","on_time","status"].forEach(key => {
    if (form.elements[key]) form.elements[key].value = seller[key] ?? "";
  });
  form.dataset.sellerId = String(seller.id);
  document.getElementById("supplierModalTitle").textContent = "Edit seller information";
  document.getElementById("supplierModalDescription").textContent = "Update this seller's contact details, technical capabilities and verification status.";
  setFormSubmitLabel(form, "Save changes");
  document.getElementById("supplierPerformanceModal")?.classList.remove("open");
  document.getElementById("supplierModal").classList.add("open");
});

document.addEventListener("keydown", event => {
  if (!["Enter", " "].includes(event.key) || event.target.closest("button,a,input,select,textarea")) return;
  const requestRow = event.target.closest("tr[data-open-request]");
  if (requestRow && event.target === requestRow) {
    event.preventDefault();
    openPurchaseRequestDetails(requestRow.dataset.openRequest);
    return;
  }
  const supplierRow = event.target.closest("[data-open-supplier]");
  if (supplierRow && event.target === supplierRow) {
    event.preventDefault();
    openSupplierPerformanceDetails(supplierRow.dataset.openSupplier);
    return;
  }
  const quoteRow = event.target.closest("tr[data-open-quote], .quote-item[data-open-quote]");
  if (quoteRow && event.target === quoteRow) {
    event.preventDefault();
    window.openQuote(quoteRow.dataset.openQuote);
  }
});

// --- Administrator request and quotation controls ---
document.addEventListener("click", event => {
  const sendPoOverviewButton = event.target.closest("[data-send-po-overview]");
  if (sendPoOverviewButton) sendPurchaseOrderOverview(sendPoOverviewButton.dataset.sendPoOverview);
  const exportPoButton = event.target.closest("[data-export-po]");
  if (exportPoButton) exportPurchaseOrder(exportPoButton.dataset.exportPo);
  const deleteButton = event.target.closest("[data-delete-request]");
  if (deleteButton) window.deleteRequest(deleteButton.dataset.deleteRequest, deleteButton.dataset.requestCode);
  const quoteButton = event.target.closest("[data-open-quote]");
  if (quoteButton && !event.target.closest("button,a,input,select,textarea")) window.openQuote(quoteButton.dataset.openQuote);
  const editQuoteButton = event.target.closest("[data-edit-quote]");
  if (editQuoteButton) window.editQuote(editQuoteButton.dataset.editQuote);
  const deleteQuoteButton = event.target.closest("[data-delete-quote]");
  if (deleteQuoteButton) window.deleteQuote(deleteQuoteButton.dataset.deleteQuote);
});
window.deleteRequest = async function(id, code) {
  if (!confirm("Delete purchase request " + code + "? Linked quotations and purchase orders will also be deleted. This cannot be undone.")) return;
  const response = await apiFetch(API + "/requests/" + id, { method: "DELETE" });
  const data = await response.json();
  if (!response.ok) return showToast(data.detail || data.error || "Could not delete request", true);
  showToast("Request " + data.deleted_request + " deleted");
  await fetchDashboard();
};

window.editQuote = async function(id) {
  try {
    const response = await apiFetch(API + "/quotes/" + id), quote = await response.json();
    if (!response.ok) throw new Error(quote.detail || "Could not load quotation");
    if (quote.has_purchase_order) throw new Error("This quotation is locked because a purchase order is linked to it.");
    const form = document.getElementById("quoteForm"); form.reset();
    document.getElementById("quoteRequest").innerHTML = (dashboardData.requests || []).map(r => `<option value="${r.id}">${escapeHtml(r.code)} - ${escapeHtml(r.material)}</option>`).join("");
    document.getElementById("quoteSupplier").innerHTML = (dashboardData.suppliers || []).map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
    ["request_id","supplier_id","unit_price","freight","tax_rate","lead_days","payment_days","note"].forEach(key => { if (form.elements[key]) form.elements[key].value = quote[key] ?? ""; });
    form.dataset.quoteId = String(id);
    { const node = document.getElementById("quoteModalTitle"); if (node) node.textContent = "Edit registered quotation"; }
    { const node = document.getElementById("quoteModalDescription"); if (node) node.textContent = "Any previous seller request email will be reset and must be sent again before PO generation."; }
    setFormSubmitLabel(form, "Save changes");
    document.getElementById("quoteDetailModal").classList.remove("open");
    document.getElementById("quoteModal").classList.add("open");
  } catch (error) { showToast(error.message, true); }
};
window.deleteQuote = async function(id) {
  if (!confirm("Delete quotation #" + id + "? This cannot be undone. Quotations linked to a purchase-order proposal are protected.")) return;
  try {
    const response = await apiFetch(API + "/quotes/" + id, {method:"DELETE"}), result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Could not delete quotation");
    document.getElementById("quoteDetailModal").classList.remove("open");
    showToast("Quotation deleted"); await fetchDashboard();
  } catch (error) { showToast(error.message, true); }
};
window.openQuote = async function(id) {
  const modal = document.getElementById("quoteDetailModal");
  const content = document.getElementById("quoteDetailContent");
  const exportButton = document.getElementById("exportQuotePdfBtn");
  if (exportButton) exportButton.disabled = true;
  window.currentQuotePdfData = null;
  document.getElementById("quoteDetailTitle").textContent = "Quotation #" + id;
  content.textContent = "Loading quotation details…";
  modal.classList.add("open");
  try {
    const response = await apiFetch(API + "/quotes/" + id);
    const q = await response.json();
    if (!response.ok) throw new Error(q.detail || "Quotation could not be loaded");
    window.currentQuotePdfData = q;
    if (exportButton) exportButton.disabled = false;
    const money = value => formatMoney(Number(value || 0));
    const safe = value => escapeHtml(String(value ?? "—"));
    const status = String(q.technical_status || "pending").toLowerCase();
    const statusLabel = status === "compliant" ? "Technically compliant" : status === "deviation" ? "Deviation to review" : status === "non_compliant" ? "Not compliant" : "Awaiting technical review";
    const statusClass = status === "compliant" ? "is-good" : status === "non_compliant" ? "is-bad" : status === "deviation" ? "is-warn" : "is-neutral";
    const dateLabel = value => value ? new Date(value).toLocaleDateString(undefined,{day:"2-digit",month:"short",year:"numeric"}) : "Not specified";
    const itemQuantity = Number(q.quantity || 0).toLocaleString() + " " + (q.unit || "");
    const recordDate = q.created_at ? new Date(q.created_at).toLocaleString() : "—";
    document.getElementById("quoteDetailTitle").textContent = "Quotation #" + id;
    content.innerHTML = `
      <div class="quote-detail-hero">
        <div class="quote-detail-hero-main">
          <span class="quote-detail-kicker">SUPPLIER SUBMISSION · ${safe(q.request_code)}</span>
          <h3>${safe(q.supplier)}</h3>
          <p>${safe(q.material)} <span>·</span> ${safe(q.category)}</p>
          <div class="quote-detail-tags"><span class="quote-detail-tag">${safe(q.priority || "Standard")} priority</span><span class="quote-detail-tag">${safe(q.request_status || "Request status unavailable")}</span><span class="quote-detail-tag">${safe(recordDate)}</span></div>
        </div>
        <div class="quote-detail-total"><small>TOTAL LANDED COST</small><strong>${money(q.total_landed)}</strong><span>Including freight and tax</span></div>
      </div>
      <div class="quote-detail-section">
        <div class="quote-detail-section-head"><div><span class="eyebrow">01 · COMMERCIAL SUMMARY</span><h4>Price breakdown</h4></div><span class="quote-detail-compliance ${statusClass}">${safe(statusLabel)}</span></div>
        <div class="quote-detail-price-grid">
          <div><small>Quantity quoted</small><b>${safe(itemQuantity)}</b></div><div><small>Unit price</small><b>${money(q.unit_price)}</b></div><div><small>Subtotal</small><b>${money(q.subtotal)}</b></div><div><small>Freight / delivery</small><b>${money(q.freight)}</b></div><div><small>Tax (${safe(q.tax_rate)}%)</small><b>${money(q.tax_amount)}</b></div><div class="quote-detail-price-total"><small>Total landed cost</small><b>${money(q.total_landed)}</b></div>
        </div>
      </div>
      <div class="quote-detail-two-col">
        <section class="quote-detail-section"><div class="quote-detail-section-head"><div><span class="eyebrow">02 · SUPPLIER</span><h4>Supplier information</h4></div></div><div class="quote-detail-info-list"><div><small>Contact person</small><b>${safe(q.supplier_contact || "Not provided")}</b></div><div><small>Email</small><b>${safe(q.supplier_email || "Not provided")}</b></div><div><small>Location</small><b>${safe(q.supplier_city || "Not provided")}</b></div></div></section>
        <section class="quote-detail-section"><div class="quote-detail-section-head"><div><span class="eyebrow">03 · FULFILMENT</span><h4>Delivery & payment</h4></div></div><div class="quote-detail-info-list"><div><small>Delivery lead time</small><b>${safe(q.lead_days)} days</b></div><div><small>Required by</small><b>${safe(dateLabel(q.required_by))}</b></div><div><small>Payment terms</small><b>Net ${safe(q.payment_days)} days</b></div><div><small>Delivery site</small><b>${safe(q.site || "Not specified")}</b></div></div></section>
      </div>
      <section class="quote-detail-section"><div class="quote-detail-section-head"><div><span class="eyebrow">04 · PROCUREMENT CONTEXT</span><h4>Linked purchase request</h4></div><span class="quote-detail-request-code">${safe(q.request_code)}</span></div><div class="quote-detail-request"><div><small>Requested material / equipment</small><b>${safe(q.material)}</b></div><div><small>Requested quantity</small><b>${safe(itemQuantity)}</b></div><div><small>Category</small><b>${safe(q.category)}</b></div><div><small>Project / site</small><b>${safe(q.site)}</b></div></div></section>
      ${q.note ? `<section class="quote-detail-section"><div class="quote-detail-section-head"><div><span class="eyebrow">05 · SELLER REMARKS</span><h4>Quotation notes</h4></div></div><p class="quote-detail-note">${safe(q.note)}</p></section>` : ""}
      <div class="quote-detail-actions">${q.has_purchase_order ? '<span class="quote-lock-note">This quotation is locked because a purchase-order proposal is linked to it.</span>' : '<button type="button" class="btn btn-ghost" data-edit-quote="' + q.id + '">Edit quotation</button><button type="button" class="btn btn-ghost reject" data-delete-quote="' + q.id + '">Delete quotation</button>'}</div>`;
    if (!q.has_purchase_order) {
      const reviewForm = document.createElement("form");
      reviewForm.className = "technical-review-form";
      const heading = document.createElement("strong");
      heading.textContent = "Technical compliance review";
      const help = document.createElement("p");
      help.textContent = "Compare the supplier's datasheets, ratings, quantities and deviations against the purchase request. A quotation cannot progress to a purchase order until marked compliant.";
      const statusLabel = document.createElement("label");
      statusLabel.textContent = "Review outcome";
      const statusSelect = document.createElement("select");
      statusSelect.name = "status";
      [["pending","Pending review"],["compliant","Compliant"],["deviation","Deviation — buyer decision required"],["non_compliant","Non-compliant"]].forEach(([value,label]) => {
        const option = document.createElement("option"); option.value = value; option.textContent = label; statusSelect.append(option);
      });
      statusSelect.value = q.technical_status || "pending";
      statusLabel.append(statusSelect);
      const notesLabel = document.createElement("label");
      notesLabel.textContent = "Evidence and review notes";
      const notes = document.createElement("textarea");
      notes.name = "notes"; notes.rows = 3; notes.maxLength = 5000;
      notes.placeholder = "Record the datasheet / standard checked, ratings, scope match and any deviations.";
      notes.value = q.technical_notes || "";
      notesLabel.append(notes);
      const submit = document.createElement("button");
      submit.type = "submit"; submit.className = "btn btn-primary"; submit.textContent = "Save technical review";
      reviewForm.append(heading, help, statusLabel, notesLabel, submit);

      const renderSavedReview = review => {
        let savedReview = content.querySelector(".technical-review-saved");
        let editReview = content.querySelector(".technical-review-edit");
        if (!savedReview) {
          savedReview = document.createElement("section");
          savedReview.className = "technical-review-saved";
          const savedTitle = document.createElement("strong");
          savedTitle.textContent = "Technical compliance review recorded";
          const savedDetail = document.createElement("p");
          savedReview.append(savedTitle, savedDetail);
          content.append(savedReview);
        }
        const savedDetail = savedReview.querySelector("p");
        const outcome = String(review.status || "pending").replaceAll("_", " ");
        const reviewedAt = review.reviewed_at ? new Date(review.reviewed_at).toLocaleString() : "";
        savedDetail.textContent = "Review outcome: " + outcome +
          (review.reviewed_by ? " · Reviewed by " + review.reviewed_by : "") +
          (reviewedAt ? " · " + reviewedAt : "");
        if (!editReview) {
          editReview = document.createElement("button");
          editReview.type = "button";
          editReview.className = "btn btn-ghost technical-review-edit";
          editReview.textContent = "Edit technical review";
          content.append(editReview);
        }
        editReview.onclick = () => {
          savedReview.hidden = true;
          editReview.hidden = true;
          reviewForm.hidden = false;
          statusSelect.focus();
        };
        savedReview.hidden = false;
        editReview.hidden = false;
        reviewForm.hidden = true;
      };
      const hasSavedReview = Boolean(q.technical_reviewed_at) && (q.technical_status || "pending") !== "pending";
      if (hasSavedReview) {
        renderSavedReview({
          status:q.technical_status,
          reviewed_by:q.technical_reviewed_by,
          reviewed_at:q.technical_reviewed_at
        });
      }
      reviewForm.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        const wasReviewed = Boolean(content.querySelector(".technical-review-saved"));
        try {
          const response = await apiFetch(API + "/quotes/" + id + "/technical-review", {
            method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify({status:statusSelect.value,notes:notes.value})
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.detail || "Could not save technical review");
          if (window.currentQuotePdfData && String(window.currentQuotePdfData.id) === String(id)) {
            window.currentQuotePdfData = {...window.currentQuotePdfData, technical_status:result.technical_status || statusSelect.value, technical_notes:notes.value, technical_reviewed_by:result.reviewed_by, technical_reviewed_at:result.reviewed_at};
          }
          if (result.technical_status && result.technical_status !== "pending") {
            renderSavedReview({
              status:result.technical_status,
              reviewed_by:result.reviewed_by,
              reviewed_at:result.reviewed_at
            });
          } else {
            const savedReview = content.querySelector(".technical-review-saved");
            const editReview = content.querySelector(".technical-review-edit");
            if (savedReview) savedReview.remove();
            if (editReview) editReview.remove();
            reviewForm.hidden = false;
          }
          const detailValues = content.querySelectorAll(".quote-detail-field");
          detailValues.forEach(field => {
            const label = field.querySelector("small")?.textContent;
            const value = field.querySelector("b");
            if (!value) return;
            if (label === "Technical compliance") value.textContent = result.technical_status || statusSelect.value;
            if (label === "Technical review notes") value.textContent = notes.value || "Not reviewed";
            if (label === "Reviewed by") value.textContent = result.reviewed_by || "Not reviewed";
            if (label === "Review date") value.textContent = result.reviewed_at || "—";
          });
          showToast(wasReviewed ? "Technical review updated" : "Technical review saved");
          // Keep the RFQ & Quotations page and this quotation detail open. Refresh dashboard data
          // in the background without rebuilding the quotation detail or changing navigation.
          fetchDashboard().catch(error => console.warn("Dashboard refresh after technical review failed:", error));
        } catch(error) {
          showToast(error.message,true);
        } finally {
          submit.disabled = false;
        }
      });
      content.append(reviewForm);
    }
  } catch (error) { content.textContent = error.message; }
};

window.exportQuotePdf = function() {
  const q = window.currentQuotePdfData;
  if (!q) { showToast("Open a quotation record before exporting it.", true); return; }
  const printWindow = window.open("", "_blank");
  if (!printWindow) { showToast("Allow pop-ups for ProcureAI to export this quotation as a PDF.", true); return; }
  const esc = value => escapeHtml(String(value ?? "—"));
  const money = value => formatMoney(Number(value || 0));
  const date = value => value ? new Date(value).toLocaleDateString(undefined,{day:"2-digit",month:"long",year:"numeric"}) : "Not specified";
  const timestamp = q.created_at ? new Date(q.created_at).toLocaleString() : "—";
  const technical = String(q.technical_status || "pending").replaceAll("_"," ");
  const technicalLabel = technical === "compliant" ? "Technically compliant" : technical === "deviation" ? "Deviation to review" : technical === "non compliant" ? "Not compliant" : "Awaiting technical review";
  const quantity = Number(q.quantity || 0).toLocaleString() + " " + (q.unit || "");
  const cell = (label,value) => '<div class="cell"><span>' + label + '</span><strong>' + value + '</strong></div>';
  const section = (number,title,body) => '<section><div class="section-head"><span>' + number + '</span><h2>' + title + '</h2></div>' + body + '</section>';
  const html = '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Quotation ' + esc(q.id) + ' - ' + esc(q.supplier) + '</title><style>' +
    '@page{size:A4;margin:15mm}*{box-sizing:border-box}body{font:11px Arial,sans-serif;color:#1d2c40;margin:0;background:#fff;line-height:1.45}' +
    '.top{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:3px solid #168463;padding:0 0 15px;margin-bottom:18px}.brand{font-size:22px;font-weight:800;letter-spacing:-1px;color:#15263d}.brand span{color:#168463}.doc{font-size:9px;letter-spacing:1.5px;color:#758397;font-weight:bold;text-align:right}' +
    'h1{font-size:22px;margin:0 0 5px;color:#14243a}.subtitle{font-size:11px;color:#617087;margin:0}.hero{display:flex;justify-content:space-between;gap:18px;background:#f1f5f8;border:1px solid #dce5ed;border-radius:10px;padding:16px;margin-bottom:16px}.hero small,.cell span,.muted{color:#718096}.hero small{font-size:9px;font-weight:bold;letter-spacing:1px}.hero h2{font-size:17px;margin:6px 0 3px}.hero p{margin:0;color:#53647a}' +
    '.total{min-width:175px;background:#152941;color:white;border-radius:8px;padding:12px}.total span{display:block;font-size:9px;color:#c5d3e1;letter-spacing:1px}.total strong{display:block;font-size:21px;margin:5px 0}section{margin:0 0 14px;page-break-inside:avoid}.section-head{display:flex;align-items:center;gap:8px;border-bottom:1px solid #e4eaf0;padding-bottom:7px;margin-bottom:9px}.section-head span{font-size:9px;font-weight:bold;color:#168463}.section-head h2{font-size:12px;margin:0;color:#1d3048}' +
    '.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.grid.two{grid-template-columns:repeat(2,minmax(0,1fr))}.cell{border:1px solid #e5eaf0;border-radius:6px;padding:9px;min-width:0}.cell span{display:block;font-size:9px;margin-bottom:4px}.cell strong{font-size:11px;overflow-wrap:anywhere}.total-cell{background:#eef7f2;border-color:#d4e9dd}.total-cell strong{color:#13734f;font-size:13px}.note{background:#f6f8fb;border-radius:6px;padding:10px;white-space:pre-wrap;overflow-wrap:anywhere}.status{display:inline-block;border-radius:20px;padding:5px 9px;background:#edf2f7;color:#46566a;font-size:9px;font-weight:bold;text-transform:capitalize}' +
    'footer{border-top:1px solid #e5eaf0;margin-top:18px;padding-top:9px;color:#8793a2;font-size:9px;display:flex;justify-content:space-between}@media print{body{-webkit-print-color-adjust:exact;print-color-adjust:exact}}' +
    '</style></head><body>' +
    '<div class="top"><div class="brand">procure<span>ai</span></div><div class="doc">PROCUREMENT DOCUMENT<br>QUOTATION RECORD · #' + esc(q.id) + '</div></div>' +
    '<h1>Supplier quotation</h1><p class="subtitle">Purchase request ' + esc(q.request_code) + ' · Record created ' + esc(timestamp) + '</p>' +
    '<div class="hero"><div><small>SUPPLIER SUBMISSION</small><h2>' + esc(q.supplier) + '</h2><p>' + esc(q.material) + ' · ' + esc(q.category) + '</p><p class="muted">Priority: ' + esc(q.priority || "Standard") + '</p></div><div class="total"><span>TOTAL LANDED COST</span><strong>' + money(q.total_landed) + '</strong><span>Including freight and tax</span></div></div>' +
    section("01","Commercial summary",'<div class="grid">' + cell("Quantity quoted",esc(quantity)) + cell("Unit price",money(q.unit_price)) + cell("Subtotal",money(q.subtotal)) + cell("Freight / delivery",money(q.freight)) + cell("Tax (" + esc(q.tax_rate) + "%)",money(q.tax_amount)) + '<div class="cell total-cell"><span>Total landed cost</span><strong>' + money(q.total_landed) + '</strong></div></div>') +
    section("02","Supplier information",'<div class="grid two">' + cell("Supplier",esc(q.supplier)) + cell("Contact person",esc(q.supplier_contact || "Not provided")) + cell("Email",esc(q.supplier_email || "Not provided")) + cell("Location",esc(q.supplier_city || "Not provided")) + '</div>') +
    section("03","Delivery & payment",'<div class="grid two">' + cell("Delivery lead time",esc(q.lead_days) + " days") + cell("Required by",date(q.required_by)) + cell("Payment terms","Net " + esc(q.payment_days) + " days") + cell("Delivery site",esc(q.site || "Not specified")) + '</div>') +
    section("04","Linked purchase request",'<div class="grid two">' + cell("Request reference",esc(q.request_code)) + cell("Request status",esc(q.request_status || "Not available")) + cell("Requested material",esc(q.material)) + cell("Requested quantity",esc(quantity)) + cell("Category",esc(q.category)) + cell("Project / site",esc(q.site || "Not specified")) + '</div>') +
    section("05","Technical compliance",'<p><span class="status">' + esc(technicalLabel) + '</span></p>' + (q.technical_notes ? '<div class="note">' + esc(q.technical_notes) + '</div>' : '<p class="muted">No technical review notes recorded.</p>') + '<p class="muted">Reviewed by: ' + esc(q.technical_reviewed_by || "Not recorded") + ' · Review date: ' + date(q.technical_reviewed_at) + '</p>') +
    (q.note ? section("06","Supplier remarks",'<div class="note">' + esc(q.note) + '</div>') : "") +
    '<footer><span>Generated from ProcureAI Industrial</span><span>Generated ' + esc(new Date().toLocaleString()) + '</span></footer>' +
    '<script>window.addEventListener("load",function(){setTimeout(function(){window.print();},400);});<\/script></body></html>';
  printWindow.document.open();
  printWindow.document.write(html);
  printWindow.document.close();
};

// --- Actions ---
window.decideOrder = async function(id, action) {
  if (!confirm(`Are you sure you want to ${action} this order?`)) return;
  const res = await apiFetch(`${API}/orders/${id}/decision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, note: "Approved via dashboard" })
  });
  if (res.ok) {
    showToast(`Order ${action}d successfully`);
    fetchDashboard();
  } else {
    const err = await res.json();
    showToast(err.error, true);
  }
};
let latestAnalysis = null;
let selectedPoQuoteId = null;
let supplierRequestEmailSent = false;
function setPoEmailState(sent, recipient) {
  supplierRequestEmailSent = Boolean(sent);
  const sendButton = document.getElementById("sendSupplierRequest");
  const generateButton = document.getElementById("confirmGeneratePo");
  const status = document.getElementById("supplierEmailStatus");
  if (sendButton) { sendButton.disabled = supplierRequestEmailSent; sendButton.textContent = supplierRequestEmailSent ? "Request emailed" : "Email request to seller"; }
  if (generateButton) generateButton.disabled = !supplierRequestEmailSent;
  if (status) status.textContent = supplierRequestEmailSent ? "Request email sent to " + recipient + ". You can now generate the PO proposal." : "The seller must receive this request email before a PO proposal can be generated.";
}
async function openPoPreview(quoteId) {
  const offer = latestAnalysis?.offers?.find(item => Number(item.id) === Number(quoteId));
  if (!offer) return showToast("Run the analysis again before generating a PO.", true);
  if (!["verified", "active"].includes(String(offer.supplier_status || "").toLowerCase()) || String(offer.supplier || "").toLowerCase().includes("[fictional demo]")) return showToast("Verify this seller before sending a request or generating a purchase order.", true);
  selectedPoQuoteId = Number(quoteId); setPoEmailState(false, "");
  const req = latestAnalysis.request, qty = Number(req.quantity);
  const subtotal = qty * Number(offer.unit_price), tax = subtotal * Number(offer.tax_rate) / 100, freight = Number(offer.freight);
  const items = [["Purchase request",req.code],["Equipment / material",req.material],["Category",req.category],["Quantity",qty.toLocaleString()+" "+req.unit],["Project / site",req.site],["Required by",req.required_by],["Selected supplier",offer.supplier],["Unit price",formatMoney(offer.unit_price)],["Subtotal",formatMoney(subtotal)],["Tax ("+offer.tax_rate+"%)",formatMoney(tax)],["Freight",formatMoney(freight)],["Commercial PO total",formatMoney(subtotal+tax+freight)],["Analysis estimated total",formatMoney(offer.estimated_total)],["Delivery lead time",offer.lead_days+" days"],["Payment terms","Net "+offer.payment_days+" days"]];
  document.getElementById("poPreviewContent").innerHTML = '<div class="po-preview-grid">'+items.map(([k,v])=>'<div class="po-preview-field"><small>'+escapeHtml(k)+'</small><b>'+escapeHtml(v)+'</b></div>').join("")+'</div><p class="po-preview-note">The commercial PO total uses the supplier’s quoted price, tax and freight. The analysis estimate is shown separately for decision support.</p><div class="po-email-step"><b>Step 1 · Send request to seller</b><p id="supplierEmailStatus">Checking seller email status…</p><button type="button" class="btn btn-ghost" id="sendSupplierRequest">Email request to seller</button></div><div class="po-approval-note"><span>Step 2 · Internal approval</span><b>The proposal will remain Pending approval. Emailing the request does not create a purchase commitment or authorize supply.</b></div>';
  document.getElementById("poPreviewModal").classList.add("open");
  try {
    const response = await apiFetch(API + "/quotes/" + selectedPoQuoteId); const detail = await response.json();
    if (!response.ok) throw new Error(detail.detail || "Could not check seller email status");
    setPoEmailState(detail.request_email_sent, detail.supplier_email || "seller");
    if (!detail.supplier_email) document.getElementById("supplierEmailStatus").textContent = "No seller email is saved. Update the seller record before sending.";
  } catch (error) { document.getElementById("supplierEmailStatus").textContent = error.message; }
  document.getElementById("sendSupplierRequest")?.addEventListener("click", async () => {
    const sendButton = document.getElementById("sendSupplierRequest"); sendButton.disabled = true; sendButton.textContent = "Sending request…";
    try {
      const sent = await apiFetch(API + "/quotes/" + selectedPoQuoteId + "/send-request", {method:"POST"}); const result = await sent.json();
      if (!sent.ok) throw new Error(result.detail || "Could not email the seller");
      setPoEmailState(true, result.recipient || "seller"); showToast(result.already_sent ? "Request email was already sent." : "Purchase request emailed to seller.");
    } catch (error) { sendButton.disabled = false; sendButton.textContent = "Email request to seller"; showToast(error.message, true); }
  }, { once:true });
}
document.getElementById("confirmGeneratePo").addEventListener("click", async () => {
  if (!selectedPoQuoteId || !supplierRequestEmailSent) return;
  const button=document.getElementById("confirmGeneratePo"); button.disabled=true; button.textContent="Creating proposal…";
  try {
    const response=await apiFetch(API+"/orders/from-analysis",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({quote_id:selectedPoQuoteId})});
    const data=await response.json(); if(!response.ok) throw new Error(data.detail||"Could not generate purchase order");
    document.getElementById("poPreviewModal").classList.remove("open"); selectedPoQuoteId=null;
    showToast("PO proposal "+data.code+" created — pending approval"); await fetchDashboard(); document.querySelector('[data-page="orders"]')?.click();
  } catch(error){showToast(error.message,true)}
  finally{button.textContent="Generate PO proposal";button.disabled=!supplierRequestEmailSent}
});
document.getElementById("runAnalysis").addEventListener("click", async () => {
  const rid = document.getElementById("analysisRequest").value;
  if (!rid) return;
  const button = document.getElementById("runAnalysis");
  const resultContainer = document.getElementById("analysisResult");
  button.disabled = true; button.textContent = "Reviewing bids…";
  resultContainer.innerHTML = '<div class="empty-state"><span><i class="hgi-stroke hgi-analytics-01" aria-hidden="true"></i></span><h3>Evaluating procurement options</h3><p>Reviewing quotations, delivery risks and possible alternatives…</p></div>';
  try {
    const res = await apiFetch(`${API}/analysis?request_id=${encodeURIComponent(rid)}`);
    const responseText = await res.text();
    let data;
    try {
      data = responseText ? JSON.parse(responseText) : {};
    } catch (_) {
      const preview = responseText.replace(/\s+/g, " ").slice(0, 180);
      throw new Error(`The server returned an unreadable response (HTTP ${res.status}). ${preview || "Please retry in a moment."}`);
    }
    if (!res.ok) throw new Error(data.detail || data.error || `Could not analyse this purchase request (HTTP ${res.status})`);
    latestAnalysis = data;
    const rec = data.recommendation;
    const preferred = data.preferred_offer;
    const judgement = data.decision_support || {};
    const engineLabel = judgement.engine === "openai" ? "AI BID JUDGEMENT" : "PROCUREMENT RULE REVIEW";
    let html = `
      <section class="bid-judgement">
        <div class="bid-judgement-top"><span class="eyebrow">${engineLabel}</span><span class="pill ${rec ? "green" : "amber"}">${escapeHtml(judgement.recommended_action || "Review completed")}</span></div>
        <h3>${escapeHtml(judgement.overall_assessment || "The procurement review is complete.")}</h3>
        <p>${escapeHtml(judgement.solution || "Review the recommendations below and complete due diligence.")}</p>
        ${judgement.caveat ? `<small>${escapeHtml(judgement.caveat)}</small>` : ""}
      </section>`;
    if (!data.offers || data.offers.length === 0) {
      html += `<section class="panel bid-no-quotes"><h3>No quotations received yet</h3><p>ProcureAI has completed a sourcing-gap review instead of stopping here. Invite suitable sellers, request comparable quotations and then run the analysis again.</p><div class="bid-next-step"><b>Recommended next step</b><span>${escapeHtml(judgement.solution || "Invite additional sellers and request complete quotations.")}</span></div></section>`;
    } else {
      if (rec) {
        html += `<div class="recommendation"><div><span class="eyebrow">SHORTLIST FOR HUMAN REVIEW</span><h3>${escapeHtml(rec.supplier)} currently meets the basic checks</h3><p>${escapeHtml(data.disclaimer || "")}</p></div><div class="recommend-price">${formatMoney(rec.estimated_total)}<br><small style="font-size:10px;color:#73877f;font-weight:400">Estimated TCO</small></div></div>`;
      } else if (preferred) {
        html += `<div class="bid-caution"><b>No offer is currently award-eligible.</b><span>${escapeHtml(preferred.supplier)} is the closest candidate by the current comparison, but still needs the issues below resolved. This is not an award recommendation.</span></div>`;
      }
      html += `<div class="analysis-table"><table><thead><tr><th>SUPPLIER</th><th>UNIT PRICE</th><th>FREIGHT</th><th>LEAD TIME</th><th>CHECK</th><th>TCO (EST.)</th><th>NEXT ACTION</th></tr></thead><tbody>`;
      data.offers.forEach(o => {
        const eligible = !!o.award_eligible;
        const review = o.ai_review || {};
        const action = eligible ? `<button class="action-btn generate-po-btn" data-generate-po="${o.id}">Review PO</button>` : `<span class="po-unavailable">${!["verified","active"].includes(String(o.supplier_status||"").toLowerCase()) ? "Verify seller" : "Resolve gaps"}</span>`;
        html += `<tr><td class="material">${escapeHtml(o.supplier)}</td><td>${formatMoney(o.unit_price)}</td><td>${formatMoney(o.freight)}</td><td>${Number(o.lead_days)} days</td><td><span class="pill ${eligible ? "green" : (o.feasible ? "amber" : "red")}">${eligible ? "Eligible for review" : (o.feasible ? "Conditional" : "Needs action")}</span></td><td><b>${formatMoney(o.estimated_total)}</b></td><td>${action}</td></tr>`;
      });
      html += `</tbody></table></div>`;
      html += `<section class="bid-review-list"><div class="panel-heading"><div><h2>Seller-by-seller judgement</h2><p>What each bidder did well, what needs to improve and the next action.</p></div></div>`;
      data.offers.forEach(o => {
        const review = o.ai_review || {};
        const list = (items, fallback) => (Array.isArray(items) && items.length ? items : [fallback]).map(x => `<li>${escapeHtml(x)}</li>`).join("");
        html += `<article class="bid-seller-review"><div class="bid-seller-heading"><div><b>${escapeHtml(o.supplier)}</b><small>Quotation #${o.id}</small></div><span class="pill ${review.risk_level === "low" ? "green" : review.risk_level === "high" ? "red" : "amber"}">${escapeHtml((review.risk_level || (o.award_eligible ? "low" : "medium")).toUpperCase())} RISK</span></div><div class="bid-review-columns"><div><h4>Strengths</h4><ul>${list(review.strengths,"Quotation received and captured for comparison.")}</ul></div><div><h4>Gaps to address</h4><ul>${list(review.gaps,(o.issues||[]).join(" ") || "Confirm technical compliance and commercial validity.")}</ul></div><div><h4>How to improve</h4><ul>${list(review.improvements,"Confirm specifications, stock, warranty and delivery commitments.")}</ul></div></div><div class="bid-next-step"><b>Recommended next action</b><span>${escapeHtml(review.next_step || "Complete due diligence before proceeding.")}</span></div></article>`;
      });
      html += `</section>`;
    }
    const alternatives = Array.isArray(judgement.alternative_recommendations) && judgement.alternative_recommendations.length
      ? judgement.alternative_recommendations
      : (data.alternatives || []);
    html += `<section class="panel bid-alternatives"><div class="panel-heading"><div><h2>Alternative sellers & sourcing options</h2><p>Potential leads not yet quoted for this request. They are not pre-approved.</p></div></div>`;
    if (alternatives.length) {
      html += `<div class="bid-alternative-grid">`;
      alternatives.forEach(s => {
        const name = s.supplier || s.name || "Potential seller";
        html += `<article><b>${escapeHtml(name)}</b><small>${escapeHtml(s.city || s.reason || "Supplier directory match")}</small><p>${escapeHtml(s.reason || "Potential alternative based on the supplier directory.")}</p><span>${escapeHtml(s.verification_note || "Confirm capability, availability, references and registration before inviting to quote.")}</span></article>`;
      });
      html += `</div>`;
    } else {
      html += `<p class="muted">No suitable unquoted seller match was found in the current supplier register. Add more suppliers or broaden the sourcing area.</p>`;
    }
    html += `<div class="bid-next-step"><b>Alternative solution</b><span>${escapeHtml(judgement.solution || "Seek revised bids, widen sourcing or review delivery sequencing.")}</span></div></section>`;
    html += `<p class="bid-disclaimer">${escapeHtml(data.disclaimer || "Decision support only. Human approval is required before any purchase commitment.")}</p>`;
    resultContainer.innerHTML = html;
  } catch (error) {
    resultContainer.innerHTML = `<div class="empty-state"><h3>Could not complete the review</h3><p>${escapeHtml(error.message)}</p></div>`;
  } finally {
    button.disabled = false; button.textContent = "Analyse quotations";
  }
});
document.addEventListener("click", event => { const trigger=event.target.closest("[data-generate-po]"); if(trigger) openPoPreview(trigger.dataset.generatePo); });
// --- Modals & Forms ---
document.querySelector('[data-modal="supplierModal"]').addEventListener("click", () => {
  const form = document.getElementById("supplierForm");
  form.reset(); delete form.dataset.sellerId;
  document.getElementById("supplierModalTitle").textContent = "Add seller information";
  document.getElementById("supplierModalDescription").textContent = "Capture the seller's identity and technical capabilities. New sellers start unverified.";
  setFormSubmitLabel(form, "Save seller");
});
document.querySelectorAll("[data-modal]").forEach(btn => {
  btn.addEventListener("click", () => {
    const modal = document.getElementById(btn.dataset.modal);
    modal.classList.add("open");
    if (btn.dataset.modal === "requestModal") {
      document.getElementById("requestForm").reset();
      document.getElementById("requestProjectId").value = "";
      populateRequestProjects();
      document.querySelector("#requestModal .modal-head h2").textContent = "Create purchase request";
    }
    if (btn.dataset.modal === "projectModal") {
      const form = document.getElementById("projectForm");
      const today = new Date();
      const due = new Date(today); due.setDate(due.getDate()+30);
      if (!form.elements.start_date.value) form.elements.start_date.value = today.toISOString().slice(0,10);
      if (!form.elements.due_date.value) form.elements.due_date.value = due.toISOString().slice(0,10);
      if (!form.elements.expected_duration_days.value) form.elements.expected_duration_days.value = "30";
      if (!form.elements.planned_purchase_requests.value) form.elements.planned_purchase_requests.value = "1";
    }
  });
});
document.querySelectorAll("[data-close]").forEach(btn => {
  btn.addEventListener("click", () => {
    const backdrop = btn.closest(".modal-backdrop");
    if (!backdrop) return;
    backdrop.classList.remove("open");
    if (backdrop.id === "requestModal") {
      document.getElementById("requestForm").reset();
      const requestForm = document.getElementById("requestForm");
      delete requestForm.dataset.requestId;
      setFormSubmitLabel(requestForm, "Create request");
      document.querySelector("#requestModal .modal-head h2").textContent = "Create purchase request";
    }
    if (backdrop.id === "quoteModal") {
      const form = document.getElementById("quoteForm");
      if (form) { form.reset(); delete form.dataset.quoteId; setFormSubmitLabel(form, "Save quotation"); }
      const title = document.getElementById("quoteModalTitle");
      const description = document.getElementById("quoteModalDescription");
      if (title) title.textContent = "Add supplier quotation";
      if (description) description.textContent = "";
    }
  });
});
const requestUnitSelect = document.getElementById("requestUnit");
const requestCustomUnitWrap = document.getElementById("requestCustomUnitWrap");
const requestCustomUnitInput = document.getElementById("requestCustomUnit");
function syncRequestCustomUnit() {
  const custom = requestUnitSelect?.value === "other";
  if (requestCustomUnitWrap) requestCustomUnitWrap.hidden = !custom;
  if (requestCustomUnitInput) requestCustomUnitInput.required = custom;
}
requestUnitSelect?.addEventListener("change", syncRequestCustomUnit);
document.getElementById("requestForm")?.addEventListener("reset", () => {
  requestCustomUnitWrap?.setAttribute("hidden", "");
  if (requestCustomUnitInput) requestCustomUnitInput.required = false;
});
const requestSourceMessage = document.getElementById("requestSourceMessage");
const requestAdditionalInformation = document.getElementById("requestAdditionalInformation");
const requestAdditionalCount = document.getElementById("requestAdditionalCount");
requestAdditionalInformation?.addEventListener("input", () => {
  if (requestAdditionalCount) requestAdditionalCount.textContent = requestAdditionalInformation.value.length.toLocaleString() + " / 8,000";
});
document.getElementById("parsePurchaseRequest")?.addEventListener("click", async () => {
  const form = document.getElementById("requestForm");
  const message = requestSourceMessage?.value.trim() || "";
  const status = document.getElementById("requestParseStatus");
  const review = document.getElementById("requestParseReview");
  const button = document.getElementById("parsePurchaseRequest");
  if (message.length < 3) { status.textContent = "Paste the purchase requirement first."; requestSourceMessage?.focus(); return; }
  button.disabled = true; button.textContent = "Parsing…";
  status.textContent = "Reading the requirement and identifying request details…";
  review.hidden = true; review.innerHTML = "";
  try {
    const response = await apiFetch(API + "/requests/parse", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({message})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not parse purchase requirement");
    const x = data.extracted || {}, filled = [];
    const setValue = (key,value) => {
      if (value !== null && value !== undefined && value !== "" && form.elements[key]) {
        form.elements[key].value = value;
        form.elements[key].dispatchEvent(new Event("change",{bubbles:true}));
        filled.push(key);
      }
    };
    setValue("material",x.material); setValue("quantity",x.quantity); setValue("unit",x.unit);
    setValue("category",x.category); setValue("site",x.site); setValue("required_by",x.required_by); setValue("priority",x.priority);
    if (x.additional_information && requestAdditionalInformation) {
      requestAdditionalInformation.value = x.additional_information;
      requestAdditionalInformation.dispatchEvent(new Event("input",{bubbles:true}));
      filled.push("additional information");
    }
    const labels = {material:"Material / item",quantity:"Quantity",unit:"Unit",category:"Category",site:"Project / site",required_by:"Required date",priority:"Priority","additional information":"Additional information"};
    const details = filled.map(key => labels[key] || key);
    review.innerHTML = "<strong>Extraction review</strong><p>" + (details.length ? "Recognised and populated: " + details.map(escapeHtml).join(", ") + "." : "No fields could be confidently identified. You can still enter the details manually.") + "</p><small>Check every populated value and complete any missing fields before creating the request. The original message is retained in Additional information so technical instructions are not lost.</small>";
    review.hidden = false;
    status.textContent = filled.length ? "Recognised " + filled.length + " field(s). Review the form before saving." : "No supported fields found. Please complete the form manually.";
    if (x.material) form.elements.material?.focus();
  } catch(error) { status.textContent = error.message; }
  finally { button.disabled = false; button.textContent = "Parse request"; }
});
document.getElementById("requestForm").addEventListener("reset", () => {
  if (requestSourceMessage) requestSourceMessage.value = "";
  const status = document.getElementById("requestParseStatus");
  if (status) status.textContent = "Paste the requirement, then parse to populate the fields below.";
  const review = document.getElementById("requestParseReview");
  if (review) { review.hidden = true; review.innerHTML = ""; }
  if (requestAdditionalCount) requestAdditionalCount.textContent = "0 / 8,000";
});
document.getElementById("requestForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const formData = new FormData(form);
  const payload = Object.fromEntries(formData.entries());
  if (payload.unit === "other") {
    payload.unit = (payload.custom_unit || "").trim();
    if (!payload.unit) {
      showToast("Enter the unit of measurement for this request.", true);
      requestCustomUnitInput?.focus();
      return;
    }
  }
  delete payload.custom_unit;
  const projectId = payload.project_id || "";
  if (!projectId) {
    showToast("Select a project workspace before creating a purchase request.", true);
    return;
  }
  const submitButton = e.target.querySelector('button[type="submit"]');
  if (submitButton) submitButton.disabled = true;
  try {
    const editingRequestId = form.dataset.requestId;
    const res = await apiFetch(editingRequestId ? `${API}/requests/${encodeURIComponent(editingRequestId)}` : `${API}/requests`, {
      method: editingRequestId ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
    });
    const result = await res.json();
    if (!res.ok) throw new Error(result.detail || result.error || "Could not create purchase request");
    document.getElementById("requestModal").classList.remove("open");
    e.target.reset();
    delete form.dataset.requestId;
    setFormSubmitLabel(form, "Create request");
    document.querySelector("#requestModal .modal-head h2").textContent = "Create purchase request";
    const rfqDispatch = result.rfq_dispatch || {};
    const rfqSent = Number(rfqDispatch.sent_count || 0), rfqFailed = Number(rfqDispatch.failed_count || 0);
    showToast(editingRequestId ? `Purchase request ${result.code} updated.` : `Purchase request ${result.code} created. RFQs emailed to ${rfqSent} eligible supplier(s)${rfqFailed ? `; ${rfqFailed} email(s) need attention` : ""}.`, !editingRequestId && rfqFailed > 0);
    await fetchDashboard();
    if (projectId && activeProjectId === projectId) await openProjectWorkspace(projectId);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    if (submitButton) submitButton.disabled = false;
  }
});
// Populate quote modal dropdowns
document.querySelector('[data-modal="quoteModal"]').addEventListener("click", () => {
  const form = document.getElementById("quoteForm");
  if (form.dataset.quoteId) return;
  form.reset();
  document.getElementById("quoteModalTitle").textContent = "Add supplier quotation";
  document.getElementById("quoteModalDescription").textContent = "";
  document.getElementById("quoteParseStatus").textContent = "Review all extracted values before saving.";
  document.getElementById("quoteParseReview").hidden = true;
  document.getElementById("quoteParseReview").innerHTML = "";
  document.getElementById("quoteExtractedLineItemLabel").hidden = true;
  document.getElementById("quoteExtractedLineItem").replaceChildren();
  parsedQuoteLineItems = [];
  setFormSubmitLabel(form, "Save quotation");
  document.getElementById("quoteRequest").innerHTML = dashboardData.requests.filter(r => r.status === "Open").map(r => `<option value="${r.id}">${escapeHtml(r.code)} - ${escapeHtml(r.material)}</option>`).join("");
  document.getElementById("quoteSupplier").innerHTML = dashboardData.suppliers.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
});
document.getElementById("parseQuoteMessage").addEventListener("click", async () => {
  const form = document.getElementById("quoteForm");
  const message = document.getElementById("quoteSourceMessage").value.trim();
  const status = document.getElementById("quoteParseStatus");
  const review = document.getElementById("quoteParseReview");
  const button = document.getElementById("parseQuoteMessage");
  const lineLabel = document.getElementById("quoteExtractedLineItemLabel");
  const linePicker = document.getElementById("quoteExtractedLineItem");
  if (message.length < 3) { status.textContent = "Paste the supplier's message first."; return; }
  button.disabled = true; button.textContent = "Parsing…"; status.textContent = "Checking the message for quotation details…";
  review.hidden = true; review.innerHTML = ""; parsedQuoteLineItems = [];
  lineLabel.hidden = true; linePicker.replaceChildren();
  try {
    const response = await apiFetch(API + "/quotes/parse", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({message})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not parse supplier message");
    const x = data.extracted || {}, filled = [];
    parsedQuoteLineItems = Array.isArray(x.line_items) ? x.line_items : [];
    const setValue = (key,value) => { if (value !== null && value !== undefined && form.elements[key]) { form.elements[key].value = value; filled.push(key); } };
    setValue("freight",x.freight); setValue("tax_rate",x.tax_rate);
    setValue("lead_days",x.lead_days); setValue("payment_days",x.payment_days);
    if (parsedQuoteLineItems.length > 1) {
      parsedQuoteLineItems.forEach((item,index) => {
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = item.description + " — " + Number(item.quantity).toLocaleString() + " " + item.unit + " @ " + currencySymbol() + Number(item.unit_price).toLocaleString(currencyLocale()) + "/" + item.price_unit;
        linePicker.append(option);
      });
      lineLabel.hidden = false;
      setValue("unit_price",parsedQuoteLineItems[0].unit_price);
      filled.push("unit_price");
    } else {
      setValue("unit_price",x.unit_price);
    }
    const selectedRequest = (dashboardData.requests || []).find(r => String(r.id) === String(form.elements.request_id.value));
    const normalizeUnit = value => ({kgs:"kg",kilogram:"kg",kilograms:"kg",pcs:"piece",pieces:"piece",units:"unit",ton:"tonne",tons:"tonne",mt:"tonne"}[String(value || "").toLowerCase()] || String(value || "").toLowerCase());
    const chosen = parsedQuoteLineItems[0] || null;
    const supplierQuantity = chosen ? chosen.quantity : x.quantity;
    const supplierUnit = chosen ? chosen.unit : x.unit;
    const quantityNote = supplierQuantity !== null && supplierQuantity !== undefined
      ? (selectedRequest ? (Math.abs(Number(selectedRequest.quantity)-Number(supplierQuantity)) < 0.000001 && normalizeUnit(selectedRequest.unit) === normalizeUnit(supplierUnit)
        ? "Supplier quantity matches the selected request."
        : "Supplier states " + Number(supplierQuantity).toLocaleString() + " " + supplierUnit + "; selected request is " + Number(selectedRequest.quantity).toLocaleString() + " " + selectedRequest.unit + ". Confirm the discrepancy manually.")
        : "Supplier quantity detected: " + Number(supplierQuantity).toLocaleString() + " " + supplierUnit + ". Select the correct purchase request to compare.")
      : "No supplier quantity was confidently recognised.";
    const lines = [];
    if (x.line_items?.length > 1) lines.push(x.line_items.length + " separately priced material lines detected. Choose the matching line above; save each item against its own purchase request.");
    if (x.unit_price !== null && !chosen) lines.push("Unit price: " + currencySymbol() + Number(x.unit_price).toLocaleString(currencyLocale()));
    if (x.freight !== null) lines.push("Freight: " + currencySymbol() + Number(x.freight).toLocaleString(currencyLocale()));
    if (x.tax_rate !== null) lines.push("Tax: " + x.tax_rate + "%");
    if (x.lead_days !== null) lines.push("Lead time: " + x.lead_days + " days");
    if (x.payment_days !== null) lines.push("Payment period: " + x.payment_days + " days");
    if (x.payment_terms) lines.push("Payment terms detected: " + x.payment_terms + ". Verify the day-based field and retain the original terms in the source message.");
    lines.push(quantityNote);
    review.innerHTML = "<strong>Extraction review</strong><ul>" + lines.map(line => "<li>" + escapeHtml(line) + "</li>").join("") + "</ul><small>Supplier quantities never overwrite requested quantities. Nothing is saved until you review and submit the quotation.</small>";
    review.hidden = false;
    status.textContent = filled.length ? "Recognised " + filled.length + " form field(s). Please verify them." : "No supported price or delivery fields found. Enter the values manually.";
  } catch(error) { status.textContent = error.message; }
  finally { button.disabled = false; button.textContent = "Parse message"; }
});
document.getElementById("quoteExtractedLineItem").addEventListener("change", event => {
  const item = parsedQuoteLineItems[Number(event.target.value)];
  if (!item) return;
  document.getElementById("quoteForm").elements.unit_price.value = item.unit_price;
  document.getElementById("quoteParseStatus").textContent = "Selected " + item.description + ". Confirm the purchase request and quantity before saving.";
});
document.getElementById("quoteForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget, payload = Object.fromEntries(new FormData(form).entries());
  const sourceMessage = String(payload.source_message || "").trim();
  delete payload.source_message;
  if (sourceMessage) payload.note = [String(payload.note || "").trim(), "Supplier's original message:\n" + sourceMessage].filter(Boolean).join("\n\n");
  ["supplier_id","request_id","lead_days","payment_days","unit_price","freight","tax_rate"].forEach(key => payload[key] = Number(payload[key]));
  const quoteId = form.dataset.quoteId;
  const res = await apiFetch(API + (quoteId ? "/quotes/" + quoteId : "/quotes"), {
    method: quoteId ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
  const result = await res.json();
  if (res.ok) {
    document.getElementById("quoteModal").classList.remove("open"); form.reset(); delete form.dataset.quoteId;
    document.getElementById("quoteModalTitle").textContent = "Add supplier quotation";
    document.getElementById("quoteModalDescription").textContent = "";
    setFormSubmitLabel(form, "Save quotation");
    showToast(quoteId ? (result.supplier_email_reset ? "Quotation updated. Re-email the seller before generating a PO." : "Quotation updated") : "Quotation saved");
    await fetchDashboard();
  } else showToast(result.detail || "Could not save quotation", true);
});
// Search typing is debounced; select changes render immediately. Reset the
// progressive window so a new filter always starts at its first result page.
const registerControlTypes = {
  requestSearch: "requests", requestStatusFilter: "requests",
  supplierSearch: "suppliers", supplierStatusFilter: "suppliers", supplierCategoryFilter: "suppliers",
  quoteSearch: "quotes", orderSearch: "orders", orderStatusFilter: "orders"
};
["requestSearch","requestStatusFilter","supplierSearch","supplierStatusFilter","supplierCategoryFilter","quoteSearch","orderSearch","orderStatusFilter"].forEach(id => {
  const control = document.getElementById(id);
  if (!control) return;
  const type = registerControlTypes[id];
  const renderFiltered = () => {
    if (type) registerPageState[type] = 1;
    renderDashboard();
  };
  if (control.tagName === "SELECT") {
    control.addEventListener("change", renderFiltered);
  } else {
    control.addEventListener("input", () => {
      if (type) registerPageState[type] = 1;
      window.clearTimeout(registerSearchTimer);
      registerSearchTimer = window.setTimeout(renderDashboard, 120);
    });
  }
});
document.querySelectorAll("[data-export]").forEach(button => button.addEventListener("click", () => exportPdf(button.dataset.export)));

// Add seller information to the shared supplier register.
document.getElementById("supplierForm").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form).entries());
  ["rating","on_time"].forEach(key => payload[key] = Number(payload[key] || 0));
  const button = form.querySelector('button[type="submit"], button:not([type])');
  if (button) button.disabled = true;
  try {
    const sellerId = form.dataset.sellerId;
    const response = await apiFetch(API + (sellerId ? "/suppliers/" + encodeURIComponent(sellerId) : "/suppliers"), { method:sellerId ? "PUT" : "POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || (sellerId ? "Could not update seller" : "Could not save seller"));
    document.getElementById("supplierModal").classList.remove("open");
    form.reset();
    delete form.dataset.sellerId;
    document.getElementById("supplierModalTitle").textContent = "Add seller information";
    document.getElementById("supplierModalDescription").textContent = "Capture the seller's identity and technical capabilities. New sellers start unverified.";
    setFormSubmitLabel(form, "Save seller");
    showToast(sellerId ? "Seller details updated" : "Seller information saved");
    await fetchDashboard();
  } catch (error) { showToast(error.message, true); }
  finally { if (button) button.disabled = false; }
});

// --- Administrator company configuration ---
function splitLines(value) { return value.split(/\r?\n|,/).map(item => item.trim()).filter(Boolean); }
async function loadCompanyProfile() {
  const response = await apiFetch(API + "/admin/company-profile");
  if (!response.ok) return;
  const profile = await response.json();
  document.getElementById("companyName").value = profile.company_name || "";
  document.getElementById("companyRegistration").value = profile.registration_number || "";
  document.getElementById("companyIndustry").value = profile.industry || "";
  document.getElementById("companyServices").value = (profile.services || []).join("\n");
  document.getElementById("companyModes").value = (profile.service_modes || []).join("\n");
  document.getElementById("companyClients").value = (profile.client_segments || []).join("\n");
  document.getElementById("companyCurrency").value = profile.currency || "NGN";
  setWorkspaceCurrency(profile.currency || "NGN");
}
document.getElementById("companyProfileForm").addEventListener("submit", async event => {
  event.preventDefault();
  const status = document.getElementById("companyProfileStatus");
  status.textContent = "Saving…";
  const payload = {
    company_name: document.getElementById("companyName").value.trim(),
    registration_number: document.getElementById("companyRegistration").value.trim(),
    industry: document.getElementById("companyIndustry").value.trim(),
    services: splitLines(document.getElementById("companyServices").value),
    service_modes: splitLines(document.getElementById("companyModes").value),
    client_segments: splitLines(document.getElementById("companyClients").value),
    currency: document.getElementById("companyCurrency").value
  };
  try {
    const response = await apiFetch(API + "/admin/company-profile", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not save company configuration");
    setWorkspaceCurrency(payload.currency);
    status.textContent = "Company configuration saved.";
    showToast("Company configuration saved");
  } catch (error) { status.textContent = error.message; showToast(error.message, true); }
});
// --- Administrator database backup and recovery ---
async function loadDatabaseBackups() {
  const status = document.getElementById("databaseBackupStatus");
  const list = document.getElementById("databaseBackupList");
  if (!status || !list) return;
  status.textContent = "Checking backup storage…";
  try {
    const response = await apiFetch(API + "/admin/database/backups");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load database backups");
    const currentCounts = data.current_counts || {};
    const currentSummary = ["projects","requests","quotes","orders","suppliers"]
      .map(key => key.replace("_", " ") + ": " + Number(currentCounts[key] || 0))
      .join(" · ");
    status.textContent = (data.automatic_backup
      ? "Automatic daily backups are enabled. Seven recent copies are retained."
      : "Automatic backups are disabled. Create a backup manually.")
      + " Current records — " + currentSummary + ".";
    list.replaceChildren();
    if (!data.backups.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "No database backups are available yet.";
      list.append(empty);
      return;
    }
    data.backups.forEach(backup => {
      const row = document.createElement("div");
      row.className = "database-backup-row";
      const meta = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = backup.filename;
      const detail = document.createElement("small");
      const counts = backup.table_counts || {};
      const recordSummary = ["projects","requests","quotes","orders"]
        .map(key => key.replace("_", " ") + " " + Number(counts[key] || 0)).join(" · ");
      detail.textContent = new Date(backup.created_at).toLocaleString() + " · "
        + Math.ceil(backup.size_bytes / 1024) + " KB · " + recordSummary
        + (backup.recoverable ? " · Contains more procurement records" : "");
      meta.append(name, detail);
      const actions = document.createElement("div");
      actions.className = "backup-row-actions";
      const verify = document.createElement("button");
      verify.type = "button";
      verify.className = "btn btn-ghost";
      verify.textContent = "Verify restore";
      verify.addEventListener("click", async () => {
        verify.disabled = true;
        status.textContent = "Testing backup in an isolated temporary database…";
        try {
          const result = await apiFetch(API + "/admin/database/backups/" + encodeURIComponent(backup.filename) + "/verify-restore", {method:"POST"});
          const body = await result.json();
          if (!result.ok) throw new Error(body.detail || "Restore verification failed");
          status.textContent = "Restore test passed: " + body.verification.table_count + " tables and " + body.verification.row_count + " rows checked. Live database was not changed.";
          showToast("Backup restore verification passed");
        } catch (error) { status.textContent = error.message; showToast(error.message, true); }
        finally { verify.disabled = false; }
      });
      const download = document.createElement("a");
      download.className = "btn btn-secondary";
      download.href = API + "/admin/database/backups/" + encodeURIComponent(backup.filename) + "/download";
      download.textContent = "Download";
      download.setAttribute("download", backup.filename);
      actions.append(verify);
      if (backup.recoverable) {
        const restore = document.createElement("button");
        restore.type = "button";
        restore.className = "btn btn-primary";
        restore.textContent = "Restore records";
        restore.addEventListener("click", async () => {
          const approved = window.confirm(
            "Restore this backup? It contains more procurement records than the live database. "
            + "The current database will first be preserved in a separate recovery snapshot. "
            + "The selected backup will then replace the live database. Continue?"
          );
          if (!approved) return;
          restore.disabled = true;
          status.textContent = "Creating a safety snapshot and restoring verified records…";
          try {
            const result = await apiFetch(
              API + "/admin/database/backups/" + encodeURIComponent(backup.filename) + "/restore",
              {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirm:true})}
            );
            const body = await result.json();
            if (!result.ok) throw new Error(body.detail || "Database restore failed");
            status.textContent = "Records restored. Safety snapshot: " + body.restore.safety_snapshot
              + ". Reconnecting to the restored workspace…";
            showToast("Database recovery completed");
            window.location.reload();
          } catch (error) {
            status.textContent = error.message;
            showToast(error.message, true);
            restore.disabled = false;
          }
        });
        actions.append(restore);
      }
      actions.append(download);
      row.append(meta, actions);
      list.append(row);
    });
  } catch (error) {
    status.textContent = error.message;
    list.replaceChildren();
  }
}
document.getElementById("createDatabaseBackup")?.addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.getElementById("databaseBackupStatus");
  button.disabled = true;
  status.textContent = "Creating and integrity-checking a database backup…";
  try {
    const response = await apiFetch(API + "/admin/database/backups", {method:"POST"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not create database backup");
    status.textContent = "Backup created and integrity checked: " + data.backup.filename;
    showToast("Database backup created");
    await loadDatabaseBackups();
  } catch (error) { status.textContent = error.message; showToast(error.message, true); }
  finally { button.disabled = false; }
});
document.getElementById("refreshDatabaseBackups")?.addEventListener("click", loadDatabaseBackups);

// --- Utilities ---
function showToast(msg, isError = false) {
  const toast = document.getElementById("toast");
  if (!toast) return;
  if (toast._hideTimer) clearTimeout(toast._hideTimer);
  toast.textContent = msg;
  toast.style.background = isError ? "#c64c55" : "#15243a";
  toast.dataset.state = isError ? "error" : "success";
  toast.classList.remove("show");
  void toast.offsetWidth;
  toast.classList.add("show");
  toast._hideTimer = setTimeout(() => {
    toast.classList.remove("show");
    toast._hideTimer = null;
  }, 3000);
}
// --- Accessible dialogs: roles, focus trap, scroll lock ---
(() => {
  const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  let activeBackdrop = null;
  let returnFocusTo = null;
  const visibleFocusable = root => [...root.querySelectorAll(FOCUSABLE)].filter(el => el.getClientRects().length > 0);

  function labelDialog(backdrop) {
    const dialog = backdrop.querySelector(".modal");
    if (!dialog) return null;
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    const heading = dialog.querySelector(".modal-head h2, .modal-head h3, h2, h3");
    if (heading) {
      if (!heading.id) heading.id = backdrop.id + "Title";
      dialog.setAttribute("aria-labelledby", heading.id);
    }
    if (!dialog.hasAttribute("tabindex")) dialog.setAttribute("tabindex", "-1");
    dialog.querySelectorAll(".close").forEach(button => {
      if (!button.getAttribute("aria-label") && !button.textContent.trim()) button.setAttribute("aria-label", "Close dialog");
    });
    return dialog;
  }

  function openDialog(backdrop) {
    const dialog = labelDialog(backdrop);
    if (!dialog) return;
    activeBackdrop = backdrop;
    returnFocusTo = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.classList.add("modal-open");
    const firstField = dialog.querySelector('input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled])');
    const target = firstField || visibleFocusable(dialog)[0] || dialog;
    requestAnimationFrame(() => target.focus({ preventScroll: true }));
  }

  function closeDialog(backdrop) {
    if (activeBackdrop !== backdrop) return;
    document.body.classList.remove("modal-open");
    activeBackdrop = null;
    const target = returnFocusTo;
    returnFocusTo = null;
    if (target && document.contains(target)) requestAnimationFrame(() => target.focus({ preventScroll: true }));
  }

  document.querySelectorAll(".modal-backdrop").forEach(labelDialog);
  const observer = new MutationObserver(mutations => {
    mutations.forEach(mutation => {
      const backdrop = mutation.target;
      if (!backdrop.classList) return;
      if (backdrop.classList.contains("open")) {
        if (activeBackdrop !== backdrop) openDialog(backdrop);
      } else if (activeBackdrop === backdrop) {
        closeDialog(backdrop);
      }
    });
  });
  document.querySelectorAll(".modal-backdrop").forEach(backdrop => observer.observe(backdrop, { attributes: true, attributeFilter: ["class"] }));

  document.addEventListener("keydown", event => {
    if (!activeBackdrop) return;
    if (event.key === "Escape") {
      event.preventDefault();
      activeBackdrop.classList.remove("open");
      return;
    }
    if (event.key !== "Tab") return;
    const dialog = activeBackdrop.querySelector(".modal");
    if (!dialog) return;
    const items = visibleFocusable(dialog);
    if (!items.length) { event.preventDefault(); dialog.focus(); return; }
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
      event.preventDefault(); first.focus();
    }
  });
})();

// Set today's date in header
document.getElementById("today").textContent = new Date().toLocaleDateString("en-GB", { weekday: "long", day: 'numeric', month: 'long', year: 'numeric' }).toUpperCase();
document.getElementById("logoutBtn").addEventListener("click", async () => {
  try { await apiFetch(`${API}/auth/logout`, { method: "POST" }); }
  finally { dashboardData = {}; (window.procureaiShowLogin || showLogin)("You have signed out."); }
});

// --- Installable ProcureAI app (PWA) ---
let deferredInstallPrompt = null;
const installAppButton = document.getElementById("installAppBtn");
const isInstalledApp = () => window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
function syncInstallButton() {
  if (!installAppButton) return;
  installAppButton.hidden = isInstalledApp();
}
window.addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  deferredInstallPrompt = event;
  syncInstallButton();
  if (installAppButton && !isInstalledApp()) installAppButton.hidden = false;
});
window.addEventListener("appinstalled", () => {
  deferredInstallPrompt = null;
  if (installAppButton) installAppButton.hidden = true;
  showToast("ProcureAI has been installed on this device.");
});
if (installAppButton) {
  installAppButton.addEventListener("click", async () => {
    if (isInstalledApp()) {
      installAppButton.hidden = true;
      return;
    }
    if (deferredInstallPrompt) {
      deferredInstallPrompt.prompt();
      const choice = await deferredInstallPrompt.userChoice;
      deferredInstallPrompt = null;
      if (choice?.outcome === "accepted") showToast("ProcureAI installation started.");
      else showToast("Installation was cancelled. You can install ProcureAI later.");
      syncInstallButton();
      return;
    }
    const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
    const instructions = isIOS
      ? "To install ProcureAI on iPhone or iPad: tap the Share button in Safari, then choose “Add to Home Screen”."
      : "To install ProcureAI: open your browser menu (⋮) and choose “Install app” or “Add to Home screen”. If that option is missing, open this site in Chrome and try again.";
    showToast(instructions);
  });
}
syncInstallButton();
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(error => {
      console.warn("ProcureAI offline support could not be enabled:", error);
    });
  }, {once:true});
}


// --- Customer procurement data and price-intelligence readiness ---
async function loadCustomerIntelligence() {
  const status = document.getElementById("intelligenceReadiness");
  if (!status) return;
  status.textContent = "Loading workspace data checks…";
  try {
    const response = await apiFetch(`${API}/mlops/customer-data/status`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not load data readiness");
    const audit = data.audit || {};
    document.getElementById("intelligenceObservations").textContent = Number(audit.usable_observations || 0).toLocaleString();
    document.getElementById("intelligenceItems").textContent = Number(audit.distinct_items || 0).toLocaleString();
    document.getElementById("intelligenceRequests").textContent = Number(audit.distinct_purchase_requests || 0).toLocaleString();
    document.getElementById("intelligenceCurrency").textContent = (audit.currencies || []).join(", ") || "Not set";
    const baseline = audit.ready_for_baseline ? "Ready for baseline evaluation" : "Collecting more history";
    const candidate = audit.ready_for_model ? "Candidate evaluation threshold reached" : "Candidate model not ready";
    const blockers = (audit.blocking_reasons || []).map(x => x.replaceAll("_", " ")).join(" · ");
    status.innerHTML = `<div class="intelligence-check-row"><b>${baseline}</b><span>${audit.ready_for_baseline ? "Threshold met" : "Not yet met"}</span></div><div class="intelligence-check-row"><b>${candidate}</b><span>${audit.ready_for_model ? "Threshold met" : "Not yet met"}</span></div><p>${blockers ? "Baseline gaps: " + blockers + "." : "Baseline readiness checks passed."}</p>`;
    document.getElementById("intelligenceConsent").checked = Boolean(data.consent?.allow_model_improvement);
    document.getElementById("intelligenceConsentStatus").textContent = data.consent?.updated_at
      ? `Preference last updated ${new Date(data.consent.updated_at).toLocaleString()}.`
      : "No model-improvement contribution preference has been saved. The default is opted out.";
  } catch (error) {
    status.textContent = error.message;
    document.getElementById("intelligenceConsentStatus").textContent = "Could not load your data preference.";
  }
}
document.getElementById("refreshIntelligence")?.addEventListener("click", loadCustomerIntelligence);
document.getElementById("intelligenceConsentForm")?.addEventListener("submit", async event => {
  event.preventDefault();
  const button = document.getElementById("saveIntelligenceConsent");
  const status = document.getElementById("intelligenceConsentStatus");
  button.disabled = true;
  status.textContent = "Saving your preference…";
  try {
    const response = await apiFetch(`${API}/mlops/customer-data/consent`, {
      method: "POST",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify({allow_model_improvement: document.getElementById("intelligenceConsent").checked})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not save data preference");
    status.textContent = data.consent.allow_model_improvement
      ? "Opt-in saved. Your workspace remains isolated; cross-customer training is not currently enabled."
      : "Opt-out saved. Your workspace data will not be included in any future model-improvement contribution under this preference.";
    showToast("Data preference saved.");
  } catch (error) {
    status.textContent = error.message;
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});

// ProcureAI connected procurement lifecycle
let lifeRequestId="",lifeRecord=null,lifeCompare=null,lifeBusy=false;
async function lifeApi(url,options={}){const r=await apiFetch(url,options),raw=await r.text();let d={};try{d=raw?JSON.parse(raw):{};}catch(e){throw new Error("Unreadable server response");}if(!r.ok)throw new Error(d.detail||("Request failed "+r.status));return d;}
function lifePill(v){const good=["compliant","matched","approved","paid"],bad=["non_compliant","exception","amount_variance","quantity_variance","held"];const s=String(v||"pending"),c=good.includes(s)?"green":bad.includes(s)?"red":"amber";const labels={compliant:"Technically compliant",deviation:"Deviation",non_compliant:"Not compliant",pending:"Not reviewed",matched:"Matched",partial_receipt:"Partial receipt",amount_variance:"Amount variance",quantity_variance:"Quantity variance",exception:"Exception",approved:"Approved for payment",paid:"Paid",held:"On hold",not_approved:"Not approved"};return '<span class="pill '+c+'">'+escapeHtml(labels[s]||s.replaceAll("_"," "))+'</span>';}
function lifeMoney(v){return formatMoney(Number(v||0));}
function lifeToday(){return new Date().toISOString().slice(0,10);}
async function loadLife(){
 const host=document.getElementById("lifecycleWorkspace"),sel=document.getElementById("lifecycleRequest");if(!host||!sel||lifeBusy)return;lifeBusy=true;host.innerHTML='<div class="lifecycle-loading">Loading procurement records…</div>';
 try{const d=await lifeApi(API+"/requests"),rows=d.requests||[],prev=lifeRequestId||sel.value;sel.innerHTML='<option value="">Select request…</option>'+rows.map(x=>'<option value="'+escapeHtml(x.id)+'">'+escapeHtml(x.code)+' · '+escapeHtml(x.material)+'</option>').join("");lifeRequestId=rows.some(x=>String(x.id)===String(prev))?String(prev):(rows[0]?String(rows[0].id):"");sel.value=lifeRequestId;if(!lifeRequestId){host.innerHTML='<div class="lifecycle-empty">No purchase requests yet. Create one to begin.</div>';return;}await loadLifeRecord();}
 catch(e){host.innerHTML='<div class="lifecycle-error">'+escapeHtml(e.message)+' <button class="btn btn-secondary" id="lifeRetry">Retry</button></div>';}finally{lifeBusy=false;}
}
async function loadLifeRecord(){
 const host=document.getElementById("lifecycleWorkspace");host.innerHTML='<div class="lifecycle-loading">Loading quotes, orders, receipts and invoices…</div>';
 const p=await Promise.all([lifeApi(API+"/requests/"+encodeURIComponent(lifeRequestId)+"/procurement-record"),lifeApi(API+"/requests/"+encodeURIComponent(lifeRequestId)+"/quotation-comparison")]);lifeRecord=p[0];lifeCompare=p[1];renderLife();
}
function renderLife(){
 const host=document.getElementById("lifecycleWorkspace"),r=lifeRecord.request||{},qs=lifeCompare.quotations||[],os=lifeRecord.purchase_orders||[],evs=lifeRecord.lifecycle_events||[];
 let html='<section class="panel lifecycle-request-summary"><div><span class="eyebrow">SOURCE REQUEST</span><h2>'+escapeHtml(r.code)+' · '+escapeHtml(r.material)+'</h2><p>'+escapeHtml(r.category||"")+' · '+r.quantity+' '+escapeHtml(r.unit||"")+' · '+escapeHtml(r.site||"")+'</p></div>'+lifePill(r.status)+'</section>';
 const counts=[["Invitations",(lifeRecord.supplier_invitations||[]).length],["Quotations",qs.length],["Purchase orders",os.length],["Receipts",os.reduce((n,o)=>n+(o.receipts||[]).length,0)],["Invoices",os.reduce((n,o)=>n+(o.invoices||[]).length,0)]];
 html+='<div class="lifecycle-stage-grid">'+counts.map(x=>'<div class="lifecycle-stage"><small>'+x[0]+'</small><b>'+x[1]+'</b></div>').join("")+'</div>';
 html+='<section class="lifecycle-section"><div class="lifecycle-section-head"><span class="eyebrow">01 · SUPPLIER OFFERS</span><h2>Quotation comparison</h2><p>Technical compliance is separate from commercial scoring. Only compliant offers are ranked; buyers decide.</p></div>';
 html+=qs.length?'<div class="lifecycle-quote-grid">'+qs.map(renderLifeQuote).join("")+'</div>':'<div class="lifecycle-empty">No quotations received yet.</div>';html+='</section>';
 html+='<section class="lifecycle-section"><div class="lifecycle-section-head"><span class="eyebrow">02 · AWARD</span><h2>Purchase-order decisions</h2><p>Every proposal requires a buyer rationale and explicit approval.</p></div>';
 html+=os.length?os.map(renderLifeOrder).join(""):'<div class="lifecycle-empty">No purchase orders yet. Evaluate a compliant quotation to create a proposal.</div>';html+='</section>';
 html+='<section class="lifecycle-section"><div class="lifecycle-section-head"><span class="eyebrow">03 · PHYSICAL DELIVERY</span><h2>Goods receipts & evidence</h2><p>Accepted quantities determine the value eligible for invoice matching.</p></div>';
 const approved=os.filter(o=>o.status==="Approved");html+=approved.length?approved.map(renderLifeReceipts).join(""):'<div class="lifecycle-empty">Goods receipt is available after PO approval.</div>';html+='</section>';
 html+='<section class="lifecycle-section"><div class="lifecycle-section-head"><span class="eyebrow">04 · PAYABLES CONTROL</span><h2>Supplier invoices & reconciliation</h2><p>Exceptions cannot be approved for payment. Approval and payment are separate actions.</p></div>';
 html+=approved.length?approved.map(renderLifeInvoices).join(""):'<div class="lifecycle-empty">Supplier invoices can be recorded against approved POs.</div>';html+='</section>';
 html+='<section class="lifecycle-section"><div class="lifecycle-section-head"><span class="eyebrow">05 · PROVENANCE</span><h2>Procurement history</h2><p>Recorded events, decisions, receipts and invoices in one chronological view.</p></div>'+renderLifeTimeline(lifeRecord)+'</section>';
 html+='<p class="lifecycle-footnote">Known limitation: POs are currently single-line records. Multi-line BOQ-wide reconciliation is not yet supported.</p>';host.innerHTML=html;
}
function renderLifeQuote(q){
 const e=q.technical_evaluation,sc=q.score_components||{},already=lifeRecord.purchase_orders.some(o=>Number(o.quote_id)===Number(q.quote_id));
 const requested=String(lifeCompare.request.technical_requirements||"").split(/[;\n]/).map(x=>x.trim()).filter(Boolean);
 const checked=new Set((e?.criteria||[]).map(x=>String(x.criterion||"").trim().toLowerCase()));
 const unverified=requested.filter(x=>!checked.has(x.toLowerCase()));
 let h='<article class="lifecycle-quote-card"><div class="lifecycle-quote-head"><div><span class="eyebrow">QUOTATION #'+q.quote_id+'</span><h3>'+escapeHtml(q.supplier)+'</h3></div>'+lifePill(q.technical_status)+'</div>';
 h+='<button type="button" class="action-btn" data-life-view-quote="'+q.quote_id+'">View original supplier quotation</button><div class="lifecycle-commercial-total"><small>Landed total</small><b>'+lifeMoney(q.landed_total)+'</b><span>Unit '+lifeMoney(q.unit_price)+' · Freight '+lifeMoney(q.freight)+' · Tax '+q.tax_rate+'%</span></div>';
 h+='<div class="lifecycle-score-grid"><div><small>Commercial</small><b>'+Number(q.commercial_score).toFixed(2)+'/100</b><span>'+(q.commercial_rank?"Rank #"+q.commercial_rank:"Not ranked")+'</span></div><div><small>Price · 70%</small><b>'+Number(sc.price.score).toFixed(1)+'</b></div><div><small>Delivery · 20%</small><b>'+Number(sc.delivery.score).toFixed(1)+'</b><span>'+q.delivery_days+' days</span></div><div><small>Payment · 10%</small><b>'+Number(sc.payment_terms.score).toFixed(1)+'</b><span>Net '+q.payment_days+'</span></div></div>';
 h+='<div class="lifecycle-tech-detail"><b>Technical requirements</b>'+(e&&e.criteria.length?'<ul>'+e.criteria.map(c=>'<li>'+escapeHtml(c.criterion)+' · '+(c.mandatory?"Mandatory":"Optional")+' · '+lifePill(c.result)+'<small>'+escapeHtml(c.evidence||"No evidence")+'</small></li>').join("")+'</ul>':'<p>No technical review recorded.</p>')+(e?'<p>'+escapeHtml(e.notes)+'</p><small>Reviewed by '+escapeHtml(e.reviewed_by)+' · '+escapeHtml(e.reviewed_at)+'</small>':"")+'</div>';
 if(unverified.length)h+='<div class="lifecycle-unverified"><b>Unverified request requirements</b><ul>'+unverified.map(x=>'<li>'+escapeHtml(x)+' · Unverified</li>').join("")+'</ul></div>';
 h+='<details class="lifecycle-editor"><summary>'+(e?"Update technical review":"Record technical review")+'</summary><form data-life-eval="'+q.quote_id+'"><label>Criteria<textarea name="criteria" rows="4" required>'+escapeHtml((e?.criteria||[]).map(c=>c.criterion+' | '+(c.mandatory?"mandatory":"optional")+' | '+c.result+' | '+(c.evidence||"")).join("\n"))+'</textarea></label><small>One per line: requirement | mandatory/optional | pass/deviation/fail | evidence</small><label>Reviewer notes<textarea name="notes" minlength="10" required>'+escapeHtml(e?.notes||"")+'</textarea></label><button class="btn btn-primary" type="submit">Save technical review</button></form></details>';
 if(q.technical_status==="compliant"&&!already)h+='<details class="lifecycle-editor"><summary>Create PO proposal</summary><form data-life-create="'+q.quote_id+'"><label>Buyer award rationale<textarea name="rationale" minlength="10" required placeholder="Explain the evidence, suitability and trade-offs."></textarea></label><button class="btn btn-primary" type="submit">Create proposal</button><small>Proposal remains pending; existing supplier and buyer-confirmation gates apply.</small></form></details>';
 else h+='<p class="lifecycle-locked-note">'+(already?"A PO already exists for this quote.":"A proposal requires a compliant technical review.")+'</p>';
 return h+'</article>';
}
function renderLifeOrder(o){
 let h='<article class="lifecycle-order-card"><div class="lifecycle-order-top"><div><span class="eyebrow">PURCHASE ORDER</span><h3>'+escapeHtml(o.code)+'</h3><p>'+escapeHtml(o.supplier)+' · '+escapeHtml(o.material)+'</p></div>'+lifePill(o.status)+'</div><div class="lifecycle-order-facts"><span><small>Quantity</small><b>'+o.quantity+' '+escapeHtml(o.unit)+'</b></span><span><small>Total</small><b>'+lifeMoney(o.total)+'</b></span><span><small>Created</small><b>'+escapeHtml(o.created_at||"—")+'</b></span></div><div class="lifecycle-award-explanation"><b>Buyer rationale</b><p>'+escapeHtml(o.buyer_rationale||"Not recorded")+'</p></div>';
 if(o.status==="Pending approval")h+='<form class="lifecycle-rationale-form" data-life-rationale="'+o.id+'"><label>Decision rationale<textarea name="rationale" minlength="10" required>'+escapeHtml(o.buyer_rationale||"")+'</textarea></label><button class="btn btn-secondary" type="submit">Save rationale</button></form><div class="lifecycle-decision-actions"><button class="btn btn-primary" data-life-decision="'+o.id+'" data-action="approve">Approve award</button><button class="btn btn-secondary" data-life-decision="'+o.id+'" data-action="reject">Reject proposal</button></div>';
 else h+='<p class="lifecycle-award-meta">Decision note: '+escapeHtml(o.decision_note||o.buyer_rationale||"—")+'</p>';return h+'</article>';
}
function renderLifeReceipts(o){
 const rs=o.receipts||[],accepted=rs.reduce((n,x)=>n+Number(x.accepted_quantity||0),0),out=Math.max(0,Number(o.quantity)-accepted);
 let h='<article class="lifecycle-work-card"><div class="lifecycle-work-head"><h3>'+escapeHtml(o.code)+' · '+escapeHtml(o.supplier)+'</h3><b>Accepted '+accepted+' · Outstanding '+out+'</b></div><div class="lifecycle-progress"><span style="width:'+Math.min(100,accepted/Math.max(1,Number(o.quantity))*100)+'%"></span></div>';
 h+=rs.map(x=>'<div class="lifecycle-receipt-row"><b>'+escapeHtml(x.receipt_number)+'</b><span>'+escapeHtml(x.delivery_date)+' · received '+x.quantity_received+' · accepted '+x.accepted_quantity+' · '+escapeHtml(x.condition)+'</span>'+((x.evidence||[]).map(ev=>'<a href="/api/receipt-evidence/'+ev.id+'" target="_blank" rel="noopener">'+escapeHtml(ev.original_filename)+'</a>').join(" "))+'</div>').join("");
 h+='<details class="lifecycle-editor"><summary>Record goods receipt</summary><form data-life-receipt="'+o.id+'"><div class="lifecycle-form-grid"><label>Delivery date<input name="delivery_date" type="date" value="'+lifeToday()+'" required></label><label>Received by<input name="received_by" required minlength="2"></label><label>Delivery note number<input name="delivery_note_number"></label><label>Condition<select name="condition"><option>intact</option><option>mixed</option><option>damaged</option><option>expired</option><option>rejected</option></select></label><label>Quantity received<input name="quantity_received" type="number" min=".001" step=".001" required></label><label>Quantity accepted<input name="accepted_quantity" type="number" min="0" step=".001"></label><label class="wide">Notes<textarea name="notes"></textarea></label><label class="wide">Delivery note / evidence<input type="file" name="evidence" accept="image/jpeg,image/png,image/webp,application/pdf"><small>JPEG, PNG, WEBP or PDF · max 12 MB</small></label></div><button class="btn btn-primary" type="submit">Save receipt</button></form></details></article>';return h;
}
function renderLifeInvoices(o){
 const inv=o.invoices||[];let h='<article class="lifecycle-work-card"><div class="lifecycle-work-head"><h3>'+escapeHtml(o.code)+' · '+escapeHtml(o.supplier)+'</h3><span>PO '+lifeMoney(o.total)+'</span></div>';
 h+=inv.map(i=>'<div class="lifecycle-invoice-row"><div><b>'+escapeHtml(i.invoice_number)+'</b><small>'+escapeHtml(i.invoice_date)+' · '+lifeMoney(i.amount)+' '+escapeHtml(i.currency||"NGN")+'</small></div><div>'+lifePill(i.reconciliation_status||"exception")+' '+lifePill(i.payment_status||"not_approved")+'<small>Variance '+lifeMoney(i.amount_variance)+'</small></div><div>'+(i.reconciliation_status==="matched"&&!["approved","paid"].includes(i.payment_status)?'<button class="action-btn" data-life-invoice="'+i.id+'" data-action="approve">Approve for payment</button>':"")+(i.payment_status==="approved"?'<button class="action-btn" data-life-invoice="'+i.id+'" data-action="mark_paid">Mark paid</button>':"")+(i.payment_status!=="paid"?'<button class="action-btn reject" data-life-invoice="'+i.id+'" data-action="hold">Hold</button>':"")+'</div></div>').join("");
 h+='<details class="lifecycle-editor"><summary>Record supplier invoice</summary><form data-life-invoice-form="'+o.id+'"><div class="lifecycle-form-grid"><label>Invoice number<input name="invoice_number" required minlength="2"></label><label>Invoice date<input name="invoice_date" type="date" value="'+lifeToday()+'" required></label><label>Due date<input name="due_date" type="date" value="'+lifeToday()+'" required></label><label>Quantity billed<input name="quantity_billed" type="number" min=".001" step=".001" required></label><label>Amount<input name="amount" type="number" min="0" step=".01" required></label><label>Currency<select name="currency"><option>NGN</option><option>USD</option><option>GBP</option><option>EUR</option></select></label><label class="wide">Notes<textarea name="notes"></textarea></label></div><button class="btn btn-primary" type="submit">Record & reconcile</button><small>Duplicate invoice numbers are rejected. Unmatched invoices cannot be approved for payment.</small></form></details></article>';return h;
}
function renderLifeTimeline(rec){
 const es=[],r=rec.request||{};if(r.created_at)es.push({date:r.created_at,actor:"System",label:"Purchase request created",detail:r.code+" · "+r.material});
 (rec.supplier_invitations||[]).forEach(x=>es.push({date:x.sent_at||x.submitted_at,actor:x.supplier,label:"Supplier invitation · "+x.status,detail:x.recipient||""}));
 (rec.quotations||[]).forEach(x=>es.push({date:x.created_at,actor:x.supplier,label:"Supplier quotation received",detail:"Quote #"+x.quote_id}));
 (rec.purchase_orders||[]).forEach(o=>{es.push({date:o.created_at,actor:o.supplier,label:"Purchase order · "+o.status,detail:o.code+" · "+(o.decision_note||o.buyer_rationale||"")});(o.receipts||[]).forEach(x=>es.push({date:x.delivery_date,actor:x.received_by,label:"Goods receipt · "+x.receipt_number,detail:"Received "+x.quantity_received+" · accepted "+x.accepted_quantity}));(o.invoices||[]).forEach(x=>es.push({date:x.invoice_date,actor:"Invoice",label:"Invoice · "+(x.reconciliation_status||"unmatched"),detail:x.invoice_number+" · "+lifeMoney(x.amount)}));});
 (rec.lifecycle_events||[]).forEach(x=>es.push({date:x.created_at,actor:x.actor,label:String(x.event_type).replaceAll("_"," "),detail:JSON.stringify(x.details||{})}));es.sort((a,b)=>String(b.date||"").localeCompare(String(a.date||"")));
 return es.length?'<ol class="lifecycle-timeline">'+es.map(x=>'<li><b>'+escapeHtml(x.label)+'</b><p>'+escapeHtml(x.detail||"")+'</p><small>'+escapeHtml(x.actor||"System")+' · '+escapeHtml(x.date||"—")+'</small></li>').join("")+'</ol>':'<div class="lifecycle-empty">No history yet.</div>';
}
function parseLifeCriteria(raw){return String(raw).split(/\r?\n/).map(x=>x.trim()).filter(Boolean).map((line,i)=>{const p=line.split("|").map(x=>x.trim());if(p.length<3||!p[0]||!["mandatory","optional"].includes((p[1]||"").toLowerCase())||!["pass","deviation","fail"].includes((p[2]||"").toLowerCase()))throw new Error("Criterion line "+(i+1)+": requirement | mandatory/optional | pass/deviation/fail | evidence");return {criterion:p[0],mandatory:p[1].toLowerCase()==="mandatory",result:p[2].toLowerCase(),evidence:p.slice(3).join(" | ")};});}
document.querySelector('.nav-item[data-page="lifecycle"]')?.addEventListener("click",loadLife);
document.getElementById("lifecycleRefresh")?.addEventListener("click",loadLife);
document.getElementById("lifeRetry")?.addEventListener("click",loadLife);
document.getElementById("lifecycleRequest")?.addEventListener("change",async e=>{lifeRequestId=e.target.value;try{await loadLifeRecord();}catch(x){document.getElementById("lifecycleWorkspace").textContent=x.message;}});
document.getElementById("lifecycleWorkspace")?.addEventListener("submit",async e=>{
 const f=e.target,ev=f.closest("[data-life-eval]"),po=f.closest("[data-life-create]"),rat=f.closest("[data-life-rationale]"),gr=f.closest("[data-life-receipt]"),iv=f.closest("[data-life-invoice-form]");if(!ev&&!po&&!rat&&!gr&&!iv)return;e.preventDefault();const b=f.querySelector('button[type="submit"]');if(b)b.disabled=true;
 try{
 if(ev){const criteria=parseLifeCriteria(f.elements.criteria.value);if(!criteria.length)throw new Error("Enter at least one criterion");await lifeApi(API+"/quotes/"+ev.dataset.lifeEval+"/evaluation",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({notes:f.elements.notes.value,criteria})});showToast("Technical evaluation saved.");}
 if(po){const rationale=f.elements.rationale.value.trim(),made=await lifeApi(API+"/orders/from-analysis",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({quote_id:Number(po.dataset.lifeCreate)})});await lifeApi(API+"/orders/"+made.id+"/award-explanation",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({rationale})});showToast("PO proposal "+made.code+" created; awaiting approval.");}
 if(rat){await lifeApi(API+"/orders/"+rat.dataset.lifeRationale+"/award-explanation",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({rationale:f.elements.rationale.value})});showToast("Buyer rationale saved.");}
 if(gr){const fd=new FormData(f),file=fd.get("evidence");fd.delete("evidence");const p=Object.fromEntries(fd.entries());p.quantity_received=Number(p.quantity_received);p.accepted_quantity=p.accepted_quantity===""?null:Number(p.accepted_quantity);const made=await lifeApi(API+"/orders/"+gr.dataset.lifeReceipt+"/receipts",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(p)});if(file&&file.size){const u=new FormData();u.append("file",file);await lifeApi(API+"/receipts/"+made.receipt.id+"/evidence",{method:"POST",body:u});}showToast("Goods receipt "+made.receipt.receipt_number+" saved.");}
 if(iv){const p=Object.fromEntries(new FormData(f).entries());p.amount=Number(p.amount);p.quantity_billed=Number(p.quantity_billed);const made=await lifeApi(API+"/orders/"+iv.dataset.lifeInvoiceForm+"/supplier-invoices",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(p)});showToast("Invoice recorded · "+made.reconciliation.status);}
 await loadLifeRecord();
 }catch(x){showToast(x.message,true);}finally{if(b&&b.isConnected)b.disabled=false;}
});
document.getElementById("lifecycleWorkspace")?.addEventListener("click",async e=>{
 const view=e.target.closest("[data-life-view-quote]");if(view){if(typeof window.openQuote==="function")window.openQuote(view.dataset.lifeViewQuote);else showToast("Open the RFQs & quotations register to inspect the original supplier offer.");return;}if(e.target.closest("#lifeRetry")){loadLife();return;} const d=e.target.closest("[data-life-decision]"),iv=e.target.closest("[data-life-invoice]");if(!d&&!iv)return;
 if(d){const id=d.dataset.lifeDecision,action=d.dataset.action,form=document.querySelector('[data-life-rationale="'+CSS.escape(id)+'"]'),rationale=form?.elements.rationale.value.trim()||"";if(rationale.length<10){showToast("Enter a buyer rationale of at least 10 characters.",true);form?.elements.rationale.focus();return;}if(!confirm(action==="approve"?"Approve this purchase-order award?":"Reject this purchase-order proposal?"))return;d.disabled=true;try{await lifeApi(API+"/orders/"+id+"/award-explanation",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({rationale})});await lifeApi(API+"/orders/"+id+"/decision",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,note:rationale})});showToast(action==="approve"?"Purchase order approved.":"Proposal rejected.");await loadLifeRecord();await fetchDashboard();}catch(x){showToast(x.message,true);d.disabled=false;}return;}
 const action=iv.dataset.action,id=iv.dataset.lifeInvoice;if(!confirm(action==="approve"?"Approve matched invoice for payment?":"Mark invoice "+(action==="mark_paid"?"paid":"on hold")+"?"))return;iv.disabled=true;try{await lifeApi(API+"/supplier-invoices/"+id+"/decision",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,note:"Reviewed in procurement lifecycle workspace."})});showToast(action==="approve"?"Invoice approved for payment.":action==="mark_paid"?"Invoice marked paid.":"Invoice held.");await loadLifeRecord();}catch(x){showToast(x.message,true);iv.disabled=false;}
});


// --- Default-workspace production volume export for offline audit ---
// The ZIP is delivered by a same-origin browser navigation, not fetched into JS memory.
document.getElementById("exportProductionVolume")?.addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.getElementById("productionVolumeExportStatus");
  const downloadLink = document.getElementById("productionVolumeExportDownload");
  if (!confirm("Create a ZIP containing the default workspace, registered company databases and delivery evidence? Treat this archive as highly confidential.")) return;
  button.disabled = true;
  downloadLink.hidden = true;
  downloadLink.removeAttribute("href");
  status.textContent = "Creating read-only database snapshots and packaging evidence…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/volume-export", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Export request failed (" + response.status + ").");
    if (!payload.download_url || !/^\/api\/admin\/maintenance\/volume-export\/[A-Za-z0-9_-]{40,100}$/.test(payload.download_url)) {
      throw new Error("The server did not return a valid one-time download link.");
    }
    downloadLink.href = payload.download_url;
    downloadLink.textContent = "Tap here to download the audit ZIP";
    downloadLink.hidden = false;
    status.textContent = "Your export is ready. Tap the download link within " + Math.ceil(Number(payload.expires_in_seconds || 300) / 60) + " minutes. The link works once and requires your active administrator session.";
    showToast("Production audit export is ready to download.");
  } catch (error) {
    status.textContent = error.message || "The production export could not be prepared.";
    showToast(status.textContent, true);
  } finally {
    button.disabled = false;
  }
});


// --- Read-only, redacted production volume audit ---
document.getElementById("runProductionVolumeAudit")?.addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.getElementById("productionVolumeAuditStatus");
  const output = document.getElementById("productionVolumeAuditReport");
  if (!confirm("Run integrity and migration checks against temporary read-only snapshots of every registered workspace? No production records will be changed.")) return;
  button.disabled = true;
  output.hidden = true;
  document.getElementById("copyProductionVolumeAuditReport")?.setAttribute("hidden", "");
  output.textContent = "";
  status.textContent = "Creating read-only snapshots and checking migration, tables, backfills, tenant coverage, foreign keys and evidence…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/volume-audit", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Audit request failed (" + response.status + ").");
    output.textContent = JSON.stringify(payload, null, 2);
    output.hidden = false;
    document.getElementById("copyProductionVolumeAuditReport")?.removeAttribute("hidden");
    status.textContent = payload.overall_status === "pass"
      ? "Audit completed: all reported checks passed. Copy or share the JSON report in this conversation."
      : "Audit completed with findings that require review. No migration was run. Copy or share the JSON report in this conversation.";
    showToast(payload.overall_status === "pass" ? "Production audit passed." : "Production audit found items requiring review.", payload.overall_status !== "pass");
  } catch (error) {
    status.textContent = error.message || "The production audit could not be completed.";
    showToast(status.textContent, true);
  } finally {
    button.disabled = false;
  }
});


// --- Read-only Stage 1 tenant migration simulation ---
document.getElementById("prepareTenantMigrationPlan")?.addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.getElementById("tenantMigrationPlanStatus");
  const output = document.getElementById("tenantMigrationPlanReport");
  if (!confirm("Simulate the Stage 1 migration against private snapshots of every registered tenant database? No live database will be changed.")) return;
  button.disabled = true;
  output.hidden = true;
  document.getElementById("copyTenantMigrationPlanReport")?.setAttribute("hidden", "");
  output.textContent = "";
  status.textContent = "Preparing private snapshots and simulating the migration independently for each tenant…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/tenant-migration-plan", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Migration plan failed (" + response.status + ").");
    output.textContent = JSON.stringify(payload, null, 2);
    output.hidden = false;
    document.getElementById("copyTenantMigrationPlanReport")?.removeAttribute("hidden");
    status.textContent = payload.all_tenants_ready
      ? "All registered tenant databases passed snapshot simulation. No production migration was run. Share this report for review before requesting execution approval."
      : "One or more tenant databases failed preflight. Do not execute migrations. Share this report for investigation.";
    showToast(payload.all_tenants_ready ? "Tenant migration plan is ready for review." : "Tenant migration preflight found blockers.", !payload.all_tenants_ready);
  } catch (error) {
    status.textContent = error.message || "The tenant migration plan could not be completed.";
    showToast(status.textContent, true);
  } finally {
    button.disabled = false;
  }
});


// --- Explicit, protected production tenant migration execution ---
const TENANT_MIGRATION_CONFIRMATION = "MIGRATE_REGISTERED_TENANTS_STAGE1";
const tenantMigrationConfirmation = document.getElementById("tenantMigrationConfirmation");
const executeTenantMigrationsButton = document.getElementById("executeTenantMigrations");
const tenantMigrationExecutionStatus = document.getElementById("tenantMigrationExecutionStatus");
const tenantMigrationExecutionReport = document.getElementById("tenantMigrationExecutionReport");
const tenantMigrationExecutionResults = document.getElementById("tenantMigrationExecutionResults");
const postMigrationAuditStatus = document.getElementById("postMigrationAuditStatus");
const postMigrationAuditButton = document.getElementById("runPostMigrationAudit");
const postMigrationAuditReport = document.getElementById("productionVolumeAuditReport");

executeTenantMigrationsButton?.addEventListener("click", async event => {
  const button = event.currentTarget;
  if (tenantMigrationConfirmation?.value !== TENANT_MIGRATION_CONFIRMATION) {
    tenantMigrationExecutionStatus.textContent = "Confirmation did not match. Enter the exact phrase shown in the placeholder; no migration was run.";
    tenantMigrationConfirmation?.focus();
    showToast("Exact migration confirmation phrase required.", true);
    return;
  }
  if (!confirm("This will execute the lifecycle prerequisite and Stage 1 migration on the four registered production tenant databases. The default database is excluded. Each tenant is re-preflighted and migrated in a protected transaction. Continue?")) return;

  button.disabled = true;
  const planButton = document.getElementById("prepareTenantMigrationPlan");
  if (planButton) planButton.disabled = true;
  postMigrationAuditButton.disabled = true;
  tenantMigrationExecutionReport.hidden = true;
  document.getElementById("copyTenantMigrationExecutionReport")?.setAttribute("hidden", "");
  tenantMigrationExecutionReport.textContent = "";
  tenantMigrationExecutionResults.hidden = true;
  tenantMigrationExecutionResults.replaceChildren();
  tenantMigrationExecutionStatus.textContent = "Rechecking all four tenant snapshots, then executing the combined migration with per-tenant transaction and rollback checks…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/tenant-migrations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirmation: TENANT_MIGRATION_CONFIRMATION })
    });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Tenant migration execution failed (" + response.status + ").");
    tenantMigrationExecutionReport.textContent = JSON.stringify(payload, null, 2);
    tenantMigrationExecutionReport.hidden = false;
    document.getElementById("copyTenantMigrationExecutionReport")?.removeAttribute("hidden");
    tenantMigrationExecutionResults.replaceChildren();
    tenantMigrationExecutionResults.hidden = false;
    (Array.isArray(payload.databases) ? payload.databases : []).forEach(row => {
      const item = document.createElement("div");
      item.setAttribute("role", "listitem");
      item.style.cssText = "display:flex;justify-content:space-between;gap:1rem;align-items:center;padding:.75rem 1rem;border:1px solid var(--border);border-radius:10px;";
      const name = document.createElement("strong");
      name.textContent = row.workspace_key || "Unlabelled tenant";
      const result = document.createElement("span");
      result.textContent = row.status || "unknown";
      item.append(name, result);
      tenantMigrationExecutionResults.append(item);
    });
    const successful = payload.execution_performed === true
      && payload.all_tenants_migrated === true
      && Array.isArray(payload.databases)
      && payload.databases.length === 4
      && payload.databases.every(row => row.status === "success");
    if (successful) {
      tenantMigrationExecutionStatus.textContent = "All four tenant migrations committed and passed their individual post-migration checks. Run the final read-only five-database audit next.";
      postMigrationAuditButton.disabled = false;
      showToast("All four tenant migrations completed. Final audit is now available.");
    } else {
      tenantMigrationExecutionStatus.textContent = payload.execution_performed === false
        ? "Execution was blocked during the all-tenant preflight. No production tenant was modified. Review the per-tenant report."
        : "Execution returned one or more unsuccessful tenant results. Review each tenant before proceeding; the final audit remains disabled.";
      showToast("Tenant migration did not complete for every tenant. Review the results.", true);
    }
  } catch (error) {
    tenantMigrationExecutionStatus.textContent = error.message || "Tenant migration execution could not be completed. Check the report before retrying.";
    showToast(tenantMigrationExecutionStatus.textContent, true);
  } finally {
    button.disabled = false;
    const planButton = document.getElementById("prepareTenantMigrationPlan");
    if (planButton) planButton.disabled = false;
  }
});

// --- Final read-only audit across default + four registered tenants ---
postMigrationAuditButton?.addEventListener("click", async event => {
  const button = event.currentTarget;
  if (!confirm("Run the read-only integrity, migration-marker, seven-table, backfill, foreign-key and evidence checks against snapshots of all five production databases? No live records will be changed.")) return;
  button.disabled = true;
  postMigrationAuditReport.hidden = true;
  document.getElementById("copyProductionVolumeAuditReport")?.setAttribute("hidden", "");
  postMigrationAuditReport.textContent = "";
  postMigrationAuditStatus.textContent = "Creating fresh read-only snapshots of the default database and all four registered tenant databases…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/volume-audit", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Final audit failed (" + response.status + ").");
    postMigrationAuditReport.textContent = JSON.stringify(payload, null, 2);
    postMigrationAuditReport.hidden = false;
    document.getElementById("copyProductionVolumeAuditReport")?.removeAttribute("hidden");
    const passed = payload.overall_status === "pass"
      && payload.database_count === 5
      && payload.registered_non_default_tenant_count === 4
      && Object.values(payload.checks || {}).every(value => value === true);
    postMigrationAuditStatus.textContent = passed
      ? "Final audit passed across all five databases. Copy or share this JSON report for independent review."
      : "Final audit completed with findings. Do not declare the migration complete until every reported check has been reviewed.";
    showToast(passed ? "Five-database audit passed." : "Five-database audit requires review.", !passed);
  } catch (error) {
    postMigrationAuditStatus.textContent = error.message || "The final five-database audit could not be completed.";
    showToast(postMigrationAuditStatus.textContent, true);
  } finally {
    button.disabled = false;
  }
});


// --- Copy redacted maintenance JSON reports ---
document.addEventListener("click", async event => {
  const button = event.target.closest("[data-copy-target]");
  if (!button) return;
  const target = document.getElementById(button.dataset.copyTarget);
  const value = target?.textContent || "";
  if (!value.trim()) {
    showToast("There is no JSON report to copy yet.", true);
    return;
  }
  const originalLabel = button.textContent;
  try {
    if (navigator.clipboard?.writeText && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      const temporary = document.createElement("textarea");
      temporary.value = value;
      temporary.setAttribute("readonly", "");
      temporary.style.position = "fixed";
      temporary.style.opacity = "0";
      document.body.append(temporary);
      temporary.select();
      const copied = document.execCommand("copy");
      temporary.remove();
      if (!copied) throw new Error("Clipboard access was denied.");
    }
    button.textContent = "Copied!";
    showToast("JSON report copied to clipboard.");
    window.setTimeout(() => { button.textContent = originalLabel; }, 1800);
  } catch (error) {
    button.textContent = originalLabel;
    showToast("Could not copy the JSON report. Select the report text and copy it manually.", true);
  }
});
