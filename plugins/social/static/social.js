const TOKEN_KEY = "pulsechat_access_token";
const SEARCH_DELAY_MS = 300;

let modalDialog = null;
let searchTimer = null;
let searchController = null;
let activeTab = "friends";
let socialSocket = null;
let socketToken = null;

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

async function apiRequest(path, { method = "GET", body, signal } = {}) {
  const token = readToken();
  if (!token) throw new Error("Войдите в аккаунт, чтобы открыть контакты.");
  const headers = new Headers({ Authorization: `Bearer ${token}` });
  const options = { method, headers, signal };
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
    options.body = JSON.stringify(body);
  }
  const response = await window.PulseCore.apiFetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    throw new Error(typeof detail === "string" ? detail : `Ошибка запроса (${response.status}).`);
  }
  return payload;
}

function initials(user) {
  const source = user.display_name || user.username || "?";
  return source
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0] || "")
    .join("")
    .toUpperCase();
}

function safeAvatarUrl(value) {
  if (!value) return null;
  try {
    const url = new URL(value, window.location.href);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function createAvatar(user, className = "social-avatar") {
  const avatar = document.createElement("span");
  avatar.className = className;
  const imageUrl = safeAvatarUrl(user.avatar_url);
  if (imageUrl) {
    const image = document.createElement("img");
    image.src = imageUrl;
    image.alt = "";
    image.loading = "lazy";
    image.addEventListener("error", () => {
      image.remove();
      avatar.textContent = initials(user);
    }, { once: true });
    avatar.append(image);
  } else {
    avatar.textContent = initials(user);
  }
  return avatar;
}

function modalMarkup() {
  return `<section class="social-modal" aria-label="Контакты и друзья">
    <header class="social-modal-heading">
      <div>
        <p class="social-eyebrow">ВАШИ КОНТАКТЫ</p>
        <h2>Друзья и поиск</h2>
      </div>
      <span class="social-heading-mark" aria-hidden="true">✦</span>
    </header>
    <label class="social-search">
      <span aria-hidden="true">⌕</span>
      <input type="search" data-social-search maxlength="80" placeholder="Поиск по @нику, #номеру или имени" aria-label="Поиск пользователей">
      <span class="social-search-hint">↵</span>
    </label>
    <section class="social-search-results" data-search-results hidden aria-live="polite"></section>
    <nav class="social-tabs" role="tablist" aria-label="Контакты">
      <button type="button" class="social-tab is-active" data-social-tab="friends" aria-selected="true">Мои друзья</button>
      <button type="button" class="social-tab" data-social-tab="requests" aria-selected="false">Заявки <span data-request-count hidden></span></button>
      <button type="button" class="social-tab" data-social-tab="blocked" aria-selected="false">Черный список</button>
    </nav>
    <section class="social-panel" data-social-panel="friends" role="tabpanel">
      <div class="social-list" data-friends-list></div>
    </section>
    <section class="social-panel" data-social-panel="requests" role="tabpanel" hidden>
      <div class="social-subheading">Входящие</div>
      <div class="social-list" data-incoming-list></div>
      <div class="social-subheading">Исходящие</div>
      <div class="social-list" data-outgoing-list></div>
    </section>
    <section class="social-panel" data-social-panel="blocked" role="tabpanel" hidden>
      <div class="social-list" data-blocked-list></div>
    </section>
  </section>`;
}

function setActiveTab(tabName) {
  activeTab = tabName;
  const root = modalDialog?.querySelector(".social-modal");
  if (!root) return;
  for (const tab of root.querySelectorAll("[data-social-tab]")) {
    const active = tab.dataset.socialTab === tabName;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
  for (const panel of root.querySelectorAll("[data-social-panel]")) {
    panel.hidden = panel.dataset.socialPanel !== tabName;
  }
  if (!root.querySelector("[data-social-search]").value.trim()) {
    root.querySelector("[data-search-results]").hidden = true;
  }
}

function openContacts(tabName = "friends") {
  if (!window.PulseCore) return;
  const overlay = modalDialog?.closest(".modal-backdrop");
  if (!modalDialog?.isConnected || !overlay || overlay.classList.contains("is-closing")) {
    modalDialog = window.PulseCore.openModal(modalMarkup(), { maxWidth: "720px" });
    bindModal(modalDialog);
  }
  setActiveTab(tabName);
  loadCurrentTab().catch(showError);
  modalDialog.querySelector("[data-social-search]").focus();
}

function showError(error) {
  window.PulseCore.showToast({
    message: error instanceof Error ? error.message : "Не удалось выполнить запрос.",
    type: "error",
  });
}

function statusLabel(user) {
  if (user.is_online) return "В сети";
  if (!user.last_seen_at) return "Не в сети";
  const seen = new Date(user.last_seen_at);
  if (Number.isNaN(seen.getTime())) return "Не в сети";
  if (Date.now() - seen.getTime() < 24 * 60 * 60 * 1000) return "Был(а) недавно";
  return `Был(а) ${new Intl.DateTimeFormat("ru", { dateStyle: "medium" }).format(seen)}`;
}

function userCard(user, { subtitle, actions = [] } = {}) {
  const card = document.createElement("article");
  card.className = "social-user-card";
  card.append(createAvatar(user));
  
  const openProfile = () => window.PulseProfile?.openUser(user.id);
  const av = createAvatar(user);
  av.style.cursor = "pointer";
  av.addEventListener("click", openProfile);
  card.append(av);

  const identity = document.createElement("div");
  identity.className = "social-user-identity";
  identity.style.cursor = "pointer";
  identity.addEventListener("click", openProfile);

  identity.className = "social-user-identity";
  const name = document.createElement("strong");
  name.textContent = user.display_name;
  const handle = document.createElement("span");
  handle.textContent = `@${user.username} · #${user.public_id}`;
  const status = document.createElement("small");
  status.className = user.is_online ? "is-online" : "";
  status.textContent = subtitle || statusLabel(user);
  identity.append(name, handle, status);
  
  if (user.bio) {
    const bio = document.createElement("p");
    bio.textContent = user.bio;
    identity.append(bio);
  }
  card.append(identity);

  if (actions.length) {
    const controls = document.createElement("div");
    controls.className = "social-user-actions";
    for (const action of actions) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = action.kind === "danger" ? "social-action is-danger" : "social-action";
      button.textContent = action.label;
      button.dataset.action = action.action;
      button.dataset.userId = String(user.id);
      if (!["noop", "open-requests"].includes(action.action)) {
        button.setAttribute("data-network-mutation", "");
      }
      if (action.disabled) button.disabled = true;
      controls.append(button);
    }
    card.append(controls);
  }
  return card;
}

function emptyState(message, icon = "✦") {
  const empty = document.createElement("div");
  empty.className = "social-empty";
  const mark = document.createElement("span");
  mark.setAttribute("aria-hidden", "true");
  mark.textContent = icon;
  const text = document.createElement("p");
  text.textContent = message;
  empty.append(mark, text);
  return empty;
}

function userActions(user) {
  const actions = [];
  if (user.relationship === "friends") {
    actions.push({ action: "open-chat", label: "Написать" });
  } else if (user.relationship === "none") {
    actions.push({ action: "request", label: "Добавить в друзья" });
  } else if (user.relationship === "outgoing_request") {
    actions.push({ action: "noop", label: "Запрос отправлен", disabled: true });
  } else if (user.relationship === "incoming_request") {
    actions.push({ action: "open-requests", label: "В друзья" });
  } else if (user.relationship === "friends") {
    actions.push({ action: "noop", label: "Уже друзья", disabled: true });
  } else if (user.relationship === "blocked_by_me") {
    actions.push({ action: "unblock", label: "Разблокировать" });
  } else {
    actions.push({ action: "noop", label: "Недоступен", disabled: true });
  }
  if (user.relationship !== "blocked_by_me" && user.relationship !== "blocked_me") {
    actions.push({ action: "block", label: "Заблокировать", kind: "danger" });
  }
  return actions;
}

function renderSearchResults(users, query) {
  const root = modalDialog.querySelector(".social-modal");
  const results = root.querySelector("[data-search-results]");
  results.replaceChildren();
  results.hidden = !query;
  for (const panel of root.querySelectorAll("[data-social-panel]")) {
    panel.hidden = Boolean(query) || panel.dataset.socialPanel !== activeTab;
  }
  if (!query) return;
  if (!users.length) {
    results.append(emptyState("Никого не нашли. Проверьте запрос и попробуйте ещё раз.", "⌕"));
    return;
  }
  const heading = document.createElement("div");
  heading.className = "social-subheading";
  heading.textContent = "Результаты поиска";
  results.append(heading);
  for (const user of users) results.append(userCard(user, { actions: userActions(user) }));
}

async function searchUsers(query) {
  searchController?.abort();
  searchController = new AbortController();
  const value = query.trim();
  if (!value) {
    renderSearchResults([], "");
    setActiveTab(activeTab);
    return;
  }
  try {
    const users = await apiRequest(
      `/api/social/search?q=${encodeURIComponent(value)}`,
      { signal: searchController.signal },
    );
    if (modalDialog?.isConnected) renderSearchResults(users, value);
  } catch (error) {
    if (error.name !== "AbortError") showError(error);
  }
}

async function loadCurrentTab() {
  if (!modalDialog?.isConnected) return;
  const root = modalDialog.querySelector(".social-modal");
  if (activeTab === "friends") {
    const data = await apiRequest("/api/social/friends");
    renderFriends(root, data);
  } else if (activeTab === "requests") {
    const data = await apiRequest("/api/social/friends");
    renderRequests(root, data);
  } else {
    const data = await apiRequest("/api/social/blocked");
    renderBlocked(root, data.blocked || []);
  }
}

async function refreshContacts() {
  if (!modalDialog?.isConnected) return;
  await loadCurrentTab();
  const query = modalDialog.querySelector("[data-social-search]")?.value.trim();
  if (query) await searchUsers(query);
}

function renderFriends(root, data) {
  setRequestCount(data.incoming.length);
  const list = root.querySelector("[data-friends-list]");
  list.replaceChildren();
  if (!data.friends.length) {
    list.append(emptyState("У вас пока нет друзей. Найдите кого-нибудь по @нику или #номеру, чтобы начать общение"));
    return;
  }
  for (const user of data.friends) {
    list.append(
      userCard(user, {
        actions: [
          { action: "open-chat", label: "Написать" },
          { action: "remove-friend", label: "Удалить", kind: "danger" },
        ],
      }),
    );
  }
}

function renderRequests(root, data) {
  const incoming = root.querySelector("[data-incoming-list]");
  const outgoing = root.querySelector("[data-outgoing-list]");
  incoming.replaceChildren();
  outgoing.replaceChildren();
  const count = data.incoming.length;
  setRequestCount(count);
  if (!count) incoming.append(emptyState("Новых заявок пока нет.", "✓"));
  for (const item of data.incoming) {
    const card = userCard(item.user, {
      subtitle: "Хочет добавить вас в друзья",
      actions: [
        { action: "accept", label: "Принять" },
        { action: "decline", label: "Отклонить", kind: "danger" },
      ],
    });
    for (const button of card.querySelectorAll("[data-action]")) {
      button.dataset.requestId = String(item.request_id);
    }
    incoming.append(card);
  }
  if (!data.outgoing.length) outgoing.append(emptyState("Вы пока никому не отправляли заявку.", "↗"));
  for (const item of data.outgoing) {
    const card = userCard(item.user, {
      subtitle: "Ожидает ответа",
      actions: [{ action: "cancel", label: "Отменить", kind: "danger" }],
    });
    for (const button of card.querySelectorAll("[data-action]")) {
      button.dataset.requestId = String(item.request_id);
    }
    outgoing.append(card);
  }
}

function setRequestCount(count) {
  for (const badge of document.querySelectorAll(
    "[data-request-count], [data-sidebar-request-count]",
  )) {
    badge.textContent = String(count);
    badge.hidden = count === 0;
    badge.style.display = count === 0 ? "none" : "inline-grid";
  }
}

function renderBlocked(root, users) {
  const list = root.querySelector("[data-blocked-list]");
  list.replaceChildren();
  if (!users.length) {
    list.append(emptyState("Черный список пуст.", "♡"));
    return;
  }
  for (const user of users) {
    list.append(
      userCard(user, {
        subtitle: "Заблокирован вами",
        actions: [{ action: "unblock", label: "Разблокировать" }],
      }),
    );
  }
}

async function handleAction(button) {
  const userId = Number(button.dataset.userId);
  const requestId = Number(button.dataset.requestId);
  const action = button.dataset.action;
  if (action === "noop") return;
  if (action === "open-requests") {
    setActiveTab("requests");
    await loadCurrentTab();
    return;
  }
  if (action === "open-chat") {
    if (!window.PulseChat?.openDirectChat) {
      throw new Error("Модуль чатов ещё загружается. Попробуйте снова.");
    }
    await window.PulseChat.openDirectChat(userId);
    window.PulseCore.closeModal();
    return;
  }

  let result;
  if (action === "request") {
    result = await apiRequest("/api/social/friends/request", {
      method: "POST",
      body: { target_user_id: userId },
    });
  } else if (action === "accept" || action === "decline") {
    result = await apiRequest("/api/social/friends/respond", {
      method: "POST",
      body: { request_id: requestId, action },
    });
  } else if (action === "cancel" || action === "remove-friend") {
    result = await apiRequest(`/api/social/friends/${userId}`, { method: "DELETE" });
  } else if (action === "block") {
    result = await apiRequest(`/api/social/block/${userId}`, { method: "POST" });
  } else if (action === "unblock") {
    result = await apiRequest(`/api/social/block/${userId}`, { method: "DELETE" });
  } else {
    return;
  }
  window.PulseCore.showToast({ message: result.message, type: "success" });
  await refreshContacts();
}

function bindModal(dialog) {
  const root = dialog.querySelector(".social-modal");
  root.querySelectorAll("[data-social-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      setActiveTab(tab.dataset.socialTab);
      loadCurrentTab().catch(showError);
    });
  });
  root.querySelector("[data-social-search]").addEventListener("input", (event) => {
    window.clearTimeout(searchTimer);
    const value = event.currentTarget.value;
    searchTimer = window.setTimeout(() => searchUsers(value), SEARCH_DELAY_MS);
  });
  root.addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (!button || button.disabled) return;
    handleAction(button).catch(showError);
  });
}

function showFriendRequestToast(event) {
  const fromUser = event.from_user;
  let removeToast = () => {};
  removeToast = window.PulseCore.showToast({
    title: "Новая заявка в друзья",
    message: `@${fromUser.username} хочет добавить вас в друзья.`,
    duration: 8000,
    actions: [
      {
        label: "Принять",
        onClick: async () => {
          try {
            await apiRequest("/api/social/friends/respond", {
              method: "POST",
              body: { request_id: event.request_id, action: "accept" },
            });
            removeToast();
            window.PulseCore.showToast({ message: "Теперь вы друзья!", type: "success" });
            await refreshContacts();
            await refreshRequestBadge();
          } catch (error) {
            showError(error);
          }
        },
      },
      {
        label: "Отклонить",
        onClick: async () => {
          try {
            await apiRequest("/api/social/friends/respond", {
              method: "POST",
              body: { request_id: event.request_id, action: "decline" },
            });
            removeToast();
            await refreshContacts();
            await refreshRequestBadge();
          } catch (error) {
            showError(error);
          }
        },
      },
    ],
  });
  const toast = document.querySelector("#toast-region .toast:last-child");
  if (toast) {
    toast.classList.add("social-request-toast");
    const avatar = createAvatar(fromUser, "social-toast-avatar");
    toast.insertBefore(avatar, toast.firstChild);
    toast.querySelectorAll(".toast-action").forEach((button) => {
      button.setAttribute("data-network-mutation", "");
    });
  }
}

async function refreshRequestBadge() {
  if (!readToken()) {
    setRequestCount(0);
    return;
  }
  const data = await apiRequest("/api/social/friends");
  setRequestCount(data.incoming.length);
}

function onSocketMessage(event) {
  let payload;
  try {
    payload = JSON.parse(event.data);
  } catch {
    return;
  }
  if (payload.type === "social.friend_request") {
    showFriendRequestToast(payload);
    refreshContacts().catch(showError);
    refreshRequestBadge().catch(showError);
  } else if (payload.type === "social.friend_accepted") {
    window.PulseCore.showToast({
      title: "Заявка принята",
      message: `Теперь вы друзья с @${payload.user.username}.`,
      type: "success",
    });
    refreshContacts().catch(showError);
    refreshRequestBadge().catch(showError);
  }
}

function syncSocket() {
  const token = readToken();
  if (token === socketToken) return;
  socialSocket?.close();
  socialSocket = null;
  socketToken = token;
  if (!token || !window.PulseCore) {
    setRequestCount(0);
    return;
  }
  const path = `/api/social/ws?token=${encodeURIComponent(token)}`;
  socialSocket = window.PulseCore.connectWebSocket(path, {
    onMessage: onSocketMessage,
    onError: () => console.warn("Social WebSocket connection failed."),
  });
  refreshRequestBadge().catch(showError);
}

function initialize() {
  if (!window.PulseCore) return;
  const cleanup = window.PulseCore.registerSlot(
    "sidebar-header-actions",
    `<button type="button" class="social-open-button" aria-label="Друзья" title="Друзья">
      <span aria-hidden="true">♧</span><span class="social-open-label">Друзья</span><span class="social-request-badge" data-sidebar-request-count hidden></span>
    </button>`,
    { order: 20 },
  );
  const friendsButton = document.querySelector(".social-open-button");
  friendsButton?.addEventListener("click", () => openContacts("friends"));
  document.querySelector(".icon-button[aria-label='Новое сообщение']")?.addEventListener("click", () => {
    openContacts("friends");
  });
  document.querySelector(".welcome-actions .primary-button")?.addEventListener(
    "click",
    (event) => {
      event.preventDefault();
      event.stopImmediatePropagation();
      openContacts("friends");
    },
    { capture: true },
  );
  document.addEventListener("storage", syncSocket);
  window.addEventListener("beforeunload", () => {
    cleanup();
    socialSocket?.close();
    window.clearInterval(tokenPoll);
  }, { once: true });
  syncSocket();
  const tokenPoll = window.setInterval(syncSocket, 1000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initialize, { once: true });
} else {
  initialize();
}
