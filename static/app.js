// --- Read-only Stage 1 tenant migration simulation ---
document.getElementById("prepareTenantMigrationPlan")?.addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.getElementById("tenantMigrationPlanStatus");
  const output = document.getElementById("tenantMigrationPlanReport");
  if (!confirm("Simulate the Stage 1 migration against private snapshots of every registered tenant database? No live database will be changed.")) return;
  button.disabled = true;
  output.hidden = true;
  output.textContent = "";
  status.textContent = "Preparing private snapshots and simulating the migration independently for each tenant…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/tenant-migration-plan", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Migration plan failed (" + response.status + ").");
    output.textContent = JSON.stringify(payload, null, 2);
    output.hidden = false;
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
  tenantMigrationExecutionReport.textContent = "";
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
  postMigrationAuditReport.textContent = "";
  postMigrationAuditStatus.textContent = "Creating fresh read-only snapshots of the default database and all four registered tenant databases…";
  try {
    const response = await apiFetch(API + "/admin/maintenance/volume-audit", { method: "POST" });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) throw new Error(payload.detail || "Final audit failed (" + response.status + ").");
    postMigrationAuditReport.textContent = JSON.stringify(payload, null, 2);
    postMigrationAuditReport.hidden = false;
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
