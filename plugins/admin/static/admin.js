const TOKEN_KEY = "pulsechat_access_token";
const ADMIN_ROLES = new Set(["admin", "moderator", "superadmin"]);
const ROLE_LABELS = {
  user: "Пользователь",
  moderator: "Модератор",
  admin: "Администратор",
  superadmin: "Суперадминистратор",
};
const REASON_LABELS = {
  spam: "Спам",
  abuse: "Оскорбления или травля",
  nsfw: "Неприемлемый контент",
  other: "Другое",
};

let currentUser = null;
let adminDialog = null;
let adminRefreshTimer = null;
let userSearchTimer = null;
let userSearchSequence = 0;
let messageObserver = null;
let currentUserToken = null;
let rejectedAuthorizationToken = null;

function readToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || sessionStorage.getItem(TOKEN_KEY);
  } catch {
    try {
      return sessionStorage.getItem(TOKEN_KEY);
    } catch {
      return null;
    }
  }
}

async function api(path, { method = "GET", body } = {}) {
  const headers = new Headers();
  const token = readToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const options = { method, headers };
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    options.body = JSON.stringify(body);
  }
  const response = await window.PulseCore.apiFetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    const error = new Error(
      typeof detail === "string" ? detail : `Ошибка запроса (${response.status}).`,
    );
    error.status = response.status;
    throw error;
  }
  return payload;
}

function toast(message, type = "info") {
  window.PulseCore.showToast({ message, type });
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function safeMediaHref(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const parsed = new URL(value.trim(), window.location.origin);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : new Intl.DateTimeFormat("ru", {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(date);
}

function pluralize(count, forms) {
  const absolute = Math.abs(count);
  const lastTwo = absolute % 100;
  const last = absolute % 10;
  if (lastTwo >= 11 && lastTwo <= 19) return forms[2];
  if (last === 1) return forms[0];
  if (last >= 2 && last <= 4) return forms[1];
  return forms[2];
}

function syncSettingsModerationEntry(dialog = document.querySelector(".auth-profile")) {
  if (!dialog) return;
  const allowed = Boolean(currentUser && ADMIN_ROLES.has(currentUser.global_role));
  const existingTab = dialog.querySelector('[data-profile-tab="moderation"]');
  const existingPanel = dialog.querySelector('[data-profile-panel="moderation"]');
  if (!allowed) {
    existingTab?.remove();
    existingPanel?.remove();
    return;
  }
  if (existingTab && existingPanel) return;

  const tabs = dialog.querySelector(".auth-profile-tabs");
  const footer = dialog.querySelector(".auth-profile-footer");
  if (!tabs || !footer) return;
  const tab = document.createElement("button");
  tab.type = "button";
  tab.className = "auth-profile-tab admin-settings-tab";
  tab.dataset.profileTab = "moderation";
  tab.setAttribute("role", "tab");
  tab.setAttribute("aria-selected", "false");
  tab.append(document.createTextNode("Модерация"));
  const badge = document.createElement("span");
  badge.className = "admin-settings-badge";
  badge.dataset.adminBadge = "";
  badge.hidden = true;
  tab.append(badge);
  tab.addEventListener("click", () => activateSettingsTab(dialog, "moderation"));

  const panel = document.createElement("section");
  panel.className = "auth-profile-panel admin-settings-panel";
  panel.dataset.profilePanel = "moderation";
  panel.hidden = true;
  const eyebrow = document.createElement("p");
  eyebrow.className = "auth-eyebrow";
  eyebrow.textContent = "УПРАВЛЕНИЕ СООБЩЕСТВОМ";
  const heading = document.createElement("h3");
  heading.textContent = "Панель модерации";
  const description = document.createElement("p");
  description.textContent = "Просматривайте жалобы, управляйте пользователями и проверяйте журнал аудита.";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "admin-settings-open";
  button.textContent = "Открыть панель управления";
  button.addEventListener("click", () => {
    window.PulseCore.closeModal();
    openAdminPanel();
  });
  panel.append(eyebrow, heading, description, button);
  tabs.append(tab);
  footer.before(panel);
}

function activateSettingsTab(dialog, selectedTab) {
  for (const panel of dialog.querySelectorAll("[data-profile-panel]")) {
    const active = panel.dataset.profilePanel === selectedTab;
    panel.hidden = !active;
    panel.classList.toggle("is-active", active);
  }
  for (const tab of dialog.querySelectorAll("[data-profile-tab]")) {
    const active = tab.dataset.profileTab === selectedTab;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
}

async function refreshAuthorization() {
  const token = readToken();
  if (!token) {
    currentUser = null;
    currentUserToken = null;
    rejectedAuthorizationToken = null;
    syncSettingsModerationEntry();
    if (adminDialog) closeDialog(adminDialog);
    return;
  }
  if (rejectedAuthorizationToken && rejectedAuthorizationToken !== token) {
    rejectedAuthorizationToken = null;
  }
  if (rejectedAuthorizationToken === token) {
    currentUser = null;
    syncSettingsModerationEntry();
    if (adminDialog) closeDialog(adminDialog);
    return;
  }

  const authState = window.PulseAuth?.getState?.();
  if (!authState?.ready || authState.token !== token) {
    currentUser = null;
    currentUserToken = null;
    syncSettingsModerationEntry();
    if (adminDialog) closeDialog(adminDialog);
    return;
  }
  if (currentUserToken === token && !currentUser) return;

  currentUser = authState.user;
  currentUserToken = token;
  const visible = Boolean(currentUser && ADMIN_ROLES.has(currentUser.global_role));
  syncSettingsModerationEntry();
  if (visible) {
    refreshReportBadge().catch((error) => {
      if ([401, 403].includes(error.status) && readToken() === token) {
        currentUser = null;
        rejectedAuthorizationToken = token;
        syncSettingsModerationEntry();
        if (adminDialog) closeDialog(adminDialog);
      } else {
        console.error("Unable to refresh the pending report count", error);
      }
    });
  } else if (adminDialog) {
    closeDialog(adminDialog);
  }
}

async function refreshReportBadge() {
  if (!currentUser || !ADMIN_ROLES.has(currentUser.global_role)) return;
  const result = await api("/api/admin/reports?status=pending");
  const count = Number(result.total || 0);
  for (const badge of document.querySelectorAll("[data-admin-badge]")) {
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.hidden = count === 0;
  }
}

function closeDialog(dialog) {
  dialog?.querySelector(".modal-close")?.click();
  if (dialog === adminDialog) adminDialog = null;
}

function openAdminPanel() {
  if (!currentUser || !ADMIN_ROLES.has(currentUser.global_role)) return;
  adminDialog = window.PulseCore.openModal(adminMarkup(), {
    maxWidth: "min(1180px, calc(100vw - 24px))",
  });
  adminDialog.classList.add("admin-panel-dialog");
  adminDialog.closest(".modal-backdrop")?.classList.add("admin-panel-backdrop");
  adminDialog.addEventListener("click", handleAdminClick);
  adminDialog.addEventListener("change", handleAdminChange);
  adminDialog.addEventListener("input", handleAdminInput);
  loadAdminTab("overview").catch(showError);
}

function adminMarkup() {
  const canReadAudit = ["admin", "superadmin"].includes(currentUser?.global_role);
  const tabs = [
    ["overview", "Обзор"],
    ["reports", "Жалобы"],
    ["users", "Пользователи"],
    ...(canReadAudit ? [["audit", "Журнал аудита"]] : []),
  ];
  return `<section class="admin-panel" aria-label="Панель модерации">
    <header class="admin-panel-header">
      <div class="admin-panel-brand"><span class="admin-panel-icon" aria-hidden="true">⬡</span><div><p>УПРАВЛЕНИЕ СООБЩЕСТВОМ</p><h2>Модерация</h2></div></div>
      <span class="admin-role-chip">${escapeHtml(ROLE_LABELS[currentUser?.global_role] || "Администратор")}</span>
    </header>
    <nav class="admin-tabs" aria-label="Разделы панели">
      ${tabs.map(([key, label], index) => `<button type="button" class="admin-tab${index === 0 ? " is-active" : ""}" data-admin-tab="${key}" aria-selected="${index === 0}">${label}</button>`).join("")}
    </nav>
    <main class="admin-panel-content" data-admin-content aria-live="polite">
      <div class="admin-loading"><span class="admin-spinner" aria-hidden="true"></span>Загружаем данные…</div>
    </main>
  </section>`;
}

async function loadAdminTab(tab) {
  if (!adminDialog) return;
  for (const button of adminDialog.querySelectorAll("[data-admin-tab]")) {
    const active = button.dataset.adminTab === tab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", String(active));
  }
  const content = adminDialog.querySelector("[data-admin-content]");
  content.innerHTML = '<div class="admin-loading"><span class="admin-spinner" aria-hidden="true"></span>Загружаем данные…</div>';
  if (tab === "overview") {
    renderOverview(await api("/api/admin/overview"));
  } else if (tab === "reports") {
    renderReports(await api("/api/admin/reports?status=pending"));
  } else if (tab === "users") {
    renderUsers(await api("/api/admin/users"));
  } else if (tab === "audit") {
    renderAudit(await api("/api/admin/audit?limit=50"));
  }
}

function renderOverview(data) {
  const content = adminDialog?.querySelector("[data-admin-content]");
  if (!content) return;
  const metrics = [
    ["Пользователи", data.total_users, "Всего аккаунтов", "users"],
    ["Сейчас в сети", data.online_users, "Активные сессии", "online"],
    ["Открытые жалобы", data.open_reports, "Ожидают решения", "reports"],
    ["Заблокированы", data.banned_users, "Аккаунты с баном", "banned"],
  ];
  content.innerHTML = `<section class="admin-overview-grid">${metrics.map(([label, value, note, key]) => `<article class="admin-metric-card metric-${key}"><span class="admin-metric-label">${label}</span><strong>${Number(value) || 0}</strong><span class="admin-metric-note">${note}</span></article>`).join("")}</section>
    <section class="admin-info-card"><span class="admin-info-mark" aria-hidden="true">✓</span><div><strong>Система модерации активна</strong><p>Действия модераторов сохраняются в журнале аудита.</p></div></section>`;
}

function renderReports(result) {
  const content = adminDialog?.querySelector("[data-admin-content]");
  if (!content) return;
  const reports = result.reports || [];
  const total = Number(result.total) || 0;
  content.innerHTML = `<div class="admin-toolbar"><div><h3>Очередь жалоб</h3><p>${total} ${pluralize(total, ["обращение", "обращения", "обращений"])} в выбранном статусе</p></div><label class="admin-select-label"><span>Статус</span><select data-report-status><option value="pending">Открытые</option><option value="resolved">Решённые</option><option value="dismissed">Отклонённые</option></select></label></div>
    ${reports.length ? `<div class="admin-report-list">${reports.map(renderReport).join("")}</div>` : '<div class="admin-empty"><span aria-hidden="true">◇</span><strong>Жалоб пока нет</strong><p>В этом разделе появятся обращения пользователей.</p></div>'}`;
}

function renderReport(report) {
  const snapshot = report.message_snapshot || {};
  const preview = snapshot.content || (snapshot.media_url ? "Медиафайл" : "Сообщение без текста");
  const mediaHref = safeMediaHref(snapshot.media_url);
  const statuses = { pending: "Открыта", resolved: "Решена", dismissed: "Отклонена" };
  const safeStatus = Object.hasOwn(statuses, report.status) ? report.status : "unknown";
  const actionButtons = report.status !== "pending" ? "" : `<div class="admin-report-actions">
    <button type="button" class="admin-button" data-report-action="dismiss" data-report-id="${report.id}">Отклонить</button>
    ${report.message_id ? `<button type="button" class="admin-button is-danger" data-report-action="delete_message" data-report-id="${report.id}">Удалить сообщение</button>` : ""}
    <button type="button" class="admin-button is-danger" data-report-action="ban_user" data-ban-duration="24h" data-report-id="${report.id}">Бан 24 ч</button>
    <button type="button" class="admin-button is-danger" data-report-action="ban_user" data-ban-duration="permanent" data-report-id="${report.id}">Бан навсегда</button>
  </div>`;
  return `<article class="admin-report-card">
    <div class="admin-report-heading"><div><strong>@${escapeHtml(report.target_username)}</strong><span class="admin-report-status status-${safeStatus}">${escapeHtml(statuses[report.status] || report.status)}</span></div><time>${escapeHtml(formatDate(report.created_at))}</time></div>
    <div class="admin-report-meta"><span>Причина: <strong>${escapeHtml(REASON_LABELS[report.reason] || report.reason)}</strong></span><span>Отправитель: @${escapeHtml(report.reporter_username)}</span></div>
    <blockquote class="admin-report-snapshot">${escapeHtml(preview)}</blockquote>
    ${mediaHref ? `<a class="admin-report-media" href="${escapeHtml(mediaHref)}" target="_blank" rel="noopener noreferrer">Открыть вложение ↗</a>` : ""}
    ${report.details ? `<p class="admin-report-details">${escapeHtml(report.details)}</p>` : ""}
    ${actionButtons}
  </article>`;
}

function renderUsers(result) {
  const content = adminDialog?.querySelector("[data-admin-content]");
  if (!content) return;
  const previousQuery = content.querySelector("[data-user-search]")?.value || "";
  const users = result.users || [];
  const canChangeRoles = ["admin", "superadmin"].includes(currentUser?.global_role);
  content.innerHTML = `<div class="admin-toolbar"><div><h3>Пользователи</h3><p>Поиск по @нику, email или #ID</p></div><label class="admin-search"><span aria-hidden="true">⌕</span><input type="search" data-user-search placeholder="@username, email или #123"></label></div>
    <div class="admin-user-list">${users.length ? users.map((user) => renderUser(user, canChangeRoles)).join("") : '<div class="admin-empty"><span aria-hidden="true">⌕</span><strong>Пользователи не найдены</strong></div>'}</div>`;
  const nextSearch = content.querySelector("[data-user-search]");
  if (nextSearch) {
    nextSearch.value = previousQuery;
    if (previousQuery) {
      nextSearch.focus();
      nextSearch.setSelectionRange(previousQuery.length, previousQuery.length);
    }
  }
}

function renderUser(user, canChangeRoles) {
  const inspectAction = `<button type="button" class="admin-button" data-user-inspect="${user.id}">Инспектор</button>`;
  const badgeClass = user.is_banned ? "is-banned" : `role-${user.global_role}`;
  const banText = user.is_banned
    ? user.banned_until
      ? `Бан до ${formatDate(user.banned_until)}`
      : "Заблокирован навсегда"
    : ROLE_LABELS[user.global_role] || user.global_role;
  const roleControl = canChangeRoles && user.global_role !== "superadmin"
    ? `<select class="admin-role-select" data-user-role="${user.id}" data-previous-role="${escapeHtml(user.global_role)}" aria-label="Роль пользователя @${escapeHtml(user.username)}">
      ${["user", "moderator", "admin"].map((role) => `<option value="${role}"${role === user.global_role ? " selected" : ""}>${ROLE_LABELS[role]}</option>`).join("")}
    </select>`
    : "";
  const canBanTarget =
    user.id !== currentUser?.id &&
    user.global_role !== "superadmin" &&
    (canChangeRoles || user.global_role === "user");
  const banAction = !canBanTarget
    ? ""
    : user.is_banned
      ? `<button type="button" class="admin-button" data-user-action="unban" data-user-id="${user.id}">Разбанить</button>`
      : `<button type="button" class="admin-button is-danger" data-user-action="ban" data-user-id="${user.id}">Бан 24 ч</button>`;
  return `<article class="admin-user-row">
    <div class="admin-user-avatar">${escapeHtml((user.display_name || user.username || "?").slice(0, 1).toUpperCase())}</div>
    <div class="admin-user-identity"><strong>${escapeHtml(user.display_name)}</strong><span>@${escapeHtml(user.username)} · #${escapeHtml(user.public_id)}</span><small>${escapeHtml(user.email)}</small></div>
    <span class="admin-user-badge ${badgeClass}">${escapeHtml(banText)}</span>
    ${inspectAction}
    ${roleControl}
    ${banAction}
  </article>`;
}


function renderAudit(result) {
  const content = adminDialog?.querySelector("[data-admin-content]");
  if (!content) return;
  const entries = result.entries || [];
  content.innerHTML = `<div class="admin-toolbar"><div><h3>Журнал аудита</h3><p>Последние ${entries.length} ${pluralize(entries.length, ["действие", "действия", "действий"])}</p></div></div>
    ${entries.length ? `<div class="admin-audit-wrap"><table class="admin-audit-table"><thead><tr><th>Время</th><th>Модератор</th><th>Действие</th><th>Пользователь</th></tr></thead><tbody>${entries.map((entry) => `<tr><td>${escapeHtml(formatDate(entry.created_at))}</td><td>@${escapeHtml(entry.actor_username)}</td><td><span class="admin-audit-action">${escapeHtml(entry.action)}</span></td><td>${entry.target_username ? `@${escapeHtml(entry.target_username)}` : "—"}</td></tr>`).join("")}</tbody></table></div>` : '<div class="admin-empty"><span aria-hidden="true">⌁</span><strong>Записей пока нет</strong><p>Решения модераторов появятся здесь.</p></div>'}`;
}

async function handleAdminClick(event) {
  const inspectBtn = event.target.closest("[data-user-inspect]");
  if (inspectBtn) {
    window.PulseProfile?.openModeratorInspector(Number(inspectBtn.dataset.userInspect));
    return;
  }
  const tab = event.target.closest("[data-admin-tab]");
  if (tab) {
    loadAdminTab(tab.dataset.adminTab).catch(showError);
    return;
  }
  const reportAction = event.target.closest("[data-report-action]");
  if (reportAction) {
    const body = {
      action: reportAction.dataset.reportAction,
      ban_duration: reportAction.dataset.banDuration || undefined,
      reason: reportAction.dataset.reportAction === "ban_user"
        ? `Решение по жалобе #${reportAction.dataset.reportId}`
        : undefined,
    };
    try {
      await api(`/api/admin/reports/${reportAction.dataset.reportId}/resolve`, {
        method: "POST",
        body,
      });
      toast("Решение по жалобе сохранено.", "success");
      await Promise.all([loadAdminTab("reports"), refreshReportBadge()]);
    } catch (error) {
      showError(error);
    }
    return;
  }
  const userAction = event.target.closest("[data-user-action]");
  if (userAction) {
    const userId = userAction.dataset.userId;
    try {
      if (userAction.dataset.userAction === "unban") {
        await api(`/api/admin/users/${userId}/unban`, { method: "POST" });
        toast("Блокировка снята.", "success");
      } else {
        await api(`/api/admin/users/${userId}/ban`, {
          method: "POST",
          body: { duration: "24h", reason: "Нарушение правил сообщества" },
        });
        toast("Пользователь заблокирован на 24 часа.", "success");
      }
      await reloadUsers();
    } catch (error) {
      showError(error);
    }
  }
}

async function handleAdminChange(event) {
  const status = event.target.closest("[data-report-status]");
  if (status) {
    try {
      const selectedStatus = status.value;
      const result = await api(`/api/admin/reports?status=${encodeURIComponent(selectedStatus)}`);
      renderReports(result);
      adminDialog.querySelector("[data-report-status]").value = selectedStatus;
    } catch (error) {
      showError(error);
    }
    return;
  }
  const role = event.target.closest("[data-user-role]");
  if (role) {
    const previousRole = role.dataset.previousRole || role.value;
    try {
      await api(`/api/admin/users/${role.dataset.userRole}/role`, {
        method: "PATCH",
        body: { role: role.value },
      });
      toast("Роль пользователя обновлена.", "success");
      role.dataset.previousRole = role.value;
      await reloadUsers();
    } catch (error) {
      role.value = previousRole;
      showError(error);
    }
  }
}

function handleAdminInput(event) {
  const search = event.target.closest("[data-user-search]");
  if (!search) return;
  const sequence = ++userSearchSequence;
  window.clearTimeout(userSearchTimer);
  userSearchTimer = window.setTimeout(() => {
    api(`/api/admin/users?q=${encodeURIComponent(search.value)}`)
      .then((result) => {
        if (sequence === userSearchSequence) renderUsers(result);
      })
      .catch((error) => {
        if (sequence === userSearchSequence) showError(error);
      });
  }, 250);
}

async function reloadUsers() {
  const search = adminDialog?.querySelector("[data-user-search]");
  const query = search?.value || "";
  const result = await api(`/api/admin/users?q=${encodeURIComponent(query)}`);
  renderUsers(result);
  const nextSearch = adminDialog?.querySelector("[data-user-search]");
  if (nextSearch) {
    nextSearch.value = query;
    nextSearch.focus();
    nextSearch.setSelectionRange(query.length, query.length);
  }
}

function showError(error) {
  toast(error instanceof Error ? error.message : "Не удалось выполнить действие.", "error");
}

function attachReportActions() {
  const workspace = document.querySelector('[data-slot="main-workspace"]');
  if (!workspace || messageObserver) return;
  const addActions = () => {
    for (const row of workspace.querySelectorAll(".chat-message-row:not(.is-mine):not(.is-ai)")) {
      const actions = row.querySelector(".chat-message-actions");
      if (!actions || actions.querySelector("[data-admin-report]")) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "admin-report-message-action";
      button.dataset.adminReport = "";
      button.dataset.messageId = row.dataset.messageId || "";
      button.textContent = "Пожаловаться";
      actions.append(button);
    }
  };
  messageObserver = new MutationObserver(addActions);
  messageObserver.observe(workspace, { childList: true, subtree: true });
  addActions();
}

async function openReportDialog(messageId) {
  const activeChatId = window.PulseChat?.getActiveChatId?.();
  if (!activeChatId || !messageId) {
    toast("Не удалось определить сообщение для жалобы.", "error");
    return;
  }
  const result = await api("/api/chat/list");
  const chat = (result.chats || []).find((item) => item.id === activeChatId);
  
  const dialog = window.PulseCore.openModal(reportMarkup(messageId, chat.peer), {
    maxWidth: "480px",
  });
  const form = dialog.querySelector("[data-report-form]");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    const fields = new FormData(form);
    try {
      await api("/api/reports", {
        method: "POST",
        body: {
          reported_user_id: Number(fields.get("reported_user_id")),
          message_id: Number(fields.get("message_id")),
          reason: fields.get("reason"),
          details: fields.get("details") || null,
        },
      });
      closeDialog(dialog);
      toast("Жалоба отправлена модераторам.", "success");
      refreshReportBadge().catch((error) => {
        console.error("Unable to refresh the pending report count", error);
      });
    } catch (error) {
      submit.disabled = false;
      showError(error);
    }
  });
}

function reportMarkup(messageId, peer) {
  return `<section class="admin-report-form">
    <p class="admin-eyebrow">БЕЗОПАСНОСТЬ СООБЩЕСТВА</p>
    <h2>Пожаловаться на сообщение</h2>
    <p class="admin-report-form-copy">Жалоба на сообщение пользователя <strong>@${escapeHtml(peer.username)}</strong> будет рассмотрена модераторами.</p>
    <form data-report-form>
      <input type="hidden" name="reported_user_id" value="${Number(peer.id)}">
      <input type="hidden" name="message_id" value="${Number(messageId)}">
      <label class="admin-form-field">Причина
        <select name="reason" required>
          <option value="spam">Спам</option>
          <option value="abuse">Оскорбления или травля</option>
          <option value="nsfw">Неприемлемый контент</option>
          <option value="other">Другое</option>
        </select>
      </label>
      <label class="admin-form-field">Комментарий <span>необязательно</span>
        <textarea name="details" maxlength="2000" rows="4" placeholder="Добавьте контекст для модератора"></textarea>
      </label>
      <button class="admin-submit-button" type="submit">Отправить жалобу</button>
    </form>
  </section>`;
}

function initialize() {
  document.addEventListener("pulsechat:auth-state", () => {
    const prevRole = currentUser?.global_role;
    refreshAuthorization()
      .then(() => {
        const nextRole = currentUser?.global_role;
        if (prevRole && nextRole && prevRole !== nextRole) {
          if (ADMIN_ROLES.has(nextRole)) {
            toast(`Вам назначена роль: ${ROLE_LABELS[nextRole] || nextRole}.`, "info");
          } else {
            toast("Права модерации были сняты.", "info");
          }
        }
      })
      .catch((error) => {
        console.error("Unable to refresh the moderation role", error);
      });
  });
  if (!window.PulseCore) return;
  attachReportActions();
  document.addEventListener("pulsechat:auth-state", () => {
    refreshAuthorization().catch((error) => {
      console.error("Unable to refresh the moderation role", error);
    });
  });
  document.addEventListener("pulsechat:settings-opened", () => {
    const authState = window.PulseAuth?.getState?.();
    if (
      authState?.ready &&
      authState.token === readToken() &&
      rejectedAuthorizationToken !== authState.token
    ) {
      currentUser = authState.user;
      currentUserToken = readToken();
    } else {
      currentUser = null;
    }
    syncSettingsModerationEntry();
    if (currentUser && ADMIN_ROLES.has(currentUser.global_role)) {
      refreshReportBadge().catch((error) => {
        console.error("Unable to refresh the pending report count", error);
      });
    }
  });
  document.addEventListener("click", (event) => {
    const reportButton = event.target.closest("[data-admin-report]");
    if (reportButton) {
      openReportDialog(Number(reportButton.dataset.messageId)).catch(showError);
    }
  });
  refreshAuthorization().catch((error) => {
    console.error("Unable to initialize the moderation panel", error);
  });
  adminRefreshTimer = window.setInterval(() => {
    refreshAuthorization().catch((error) => {
      console.error("Unable to refresh the moderation role", error);
    });
  }, 60000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initialize, { once: true });
} else {
  initialize();
}
