const PROFILE_TOKEN_KEY = "pulsechat_access_token";
const ADMIN_ROLES = new Set(["moderator", "admin", "superadmin"]);

let activeProfileModalKey = null;
let activeBackdrop = null;

function readToken() {
  try {
    return localStorage.getItem(PROFILE_TOKEN_KEY) || sessionStorage.getItem(PROFILE_TOKEN_KEY);
  } catch {
    try {
      return sessionStorage.getItem(PROFILE_TOKEN_KEY);
    } catch {
      return null;
    }
  }
}

async function profileApi(path, { method = "GET", body } = {}) {
  const token = readToken();
  if (!token) throw new Error("Войдите в аккаунт.");
  const headers = new Headers({ Authorization: `Bearer ${token}` });
  const options = { method, headers };
  if (body !== undefined) {
    if (body instanceof FormData) {
      options.body = body;
    } else {
      headers.set("Content-Type", "application/json");
      options.body = JSON.stringify(body);
    }
  }
  const response = await window.PulseCore.apiFetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    throw new Error(typeof detail === "string" ? detail : `Ошибка запроса (${response.status}).`);
  }
  return payload;
}

function toast(message, type = "info") {
  window.PulseCore?.showToast({ message, type });
}

function getCurrentAuthUser() {
  return window.PulseAuth?.getState?.()?.user || null;
}

function isModeratorOrAdmin() {
  const role = getCurrentAuthUser()?.global_role;
  return Boolean(role && ADMIN_ROLES.has(role));
}

function formatRuDate(value, withTime = false) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("ru", {
    dateStyle: "long",
    ...(withTime ? { timeStyle: "short" } : {}),
  }).format(date);
}

function pluralMembers(count) {
  const n = Math.abs(Number(count) || 0);
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return `${n} участник`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${n} участника`;
  return `${n} участников`;
}

function closeActiveProfileModal() {
  activeProfileModalKey = null;
  if (activeBackdrop) {
    const el = activeBackdrop;
    activeBackdrop = null;
    el.classList.remove("is-open");
    window.setTimeout(() => el.remove(), 180);
  }
}

function openLargeAvatar(url, label = "Фото") {
  if (!url) {
    toast(`${label}: фото не установлено.`, "info");
    return;
  }
  if (window.PulseMedia?.openLightbox) {
    window.PulseMedia.openLightbox(url);
  } else {
    window.open(url, "_blank", "noopener,noreferrer");
  }
}

function renderAvatarBox(container, { title, avatarUrl, isGroup = false }) {
  container.replaceChildren();
  const fallback = (title || (isGroup ? "Г" : "?")).slice(0, 1).toUpperCase();
  if (avatarUrl) {
    const img = document.createElement("img");
    img.src = avatarUrl;
    img.alt = "";
    img.addEventListener(
      "error",
      () => {
        img.remove();
        container.textContent = fallback;
      },
      { once: true },
    );
    container.append(img);
  } else {
    container.textContent = fallback;
  }
}

/* ================= ПОЛНЫЙ ЭКРАН МЕДИА, ССЫЛОК И АУДИО ================= */

function openChatMediaGallery(chatId, title, initialTab = "media") {
  const backdrop = document.createElement("div");
  backdrop.className = "profile-modal-backdrop is-nested";
  backdrop.innerHTML = `
    <div class="profile-media-modal" role="dialog" aria-modal="true" aria-label="Медиа, ссылки и голосовые">
      <header class="profile-drawer-header">
        <button type="button" class="profile-icon-btn" data-close-media aria-label="Назад">←</button>
        <div>
          <h3>Медиа, ссылки и аудио</h3>
          <small data-media-subtitle></small>
        </div>
      </header>
      <nav class="profile-media-tabs" role="tablist">
        <button type="button" class="profile-media-tab is-active" data-media-tab="media">Фото и видео</button>
        <button type="button" class="profile-media-tab" data-media-tab="links">Ссылки</button>
        <button type="button" class="profile-media-tab" data-media-tab="audio">Голосовые</button>
      </nav>
      <div class="profile-media-body" data-media-body></div>
    </div>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  backdrop.querySelector("[data-media-subtitle]").textContent = title || "";
  const body = backdrop.querySelector("[data-media-body]");
  let currentTab = initialTab;
  let beforeId = null;
  let hasMore = false;
  let loading = false;

  const close = () => {
    backdrop.classList.remove("is-open");
    window.setTimeout(() => backdrop.remove(), 180);
  };
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop || e.target.closest("[data-close-media]")) close();
  });

  function renderItems(items, append = false) {
    if (!append) body.replaceChildren();
    if (!items.length && !append) {
      const empty = document.createElement("div");
      empty.className = "profile-empty";
      empty.textContent = "В этом разделе пока ничего нет.";
      body.append(empty);
      return;
    }

    let grid = body.querySelector(".profile-media-full-grid");
    if (currentTab === "media" && !grid) {
      grid = document.createElement("div");
      grid.className = "profile-media-full-grid";
      body.append(grid);
    }

    for (const item of items) {
      if (currentTab === "media") {
        const cell = document.createElement("button");
        cell.type = "button";
        cell.className = "profile-media-cell";
        if (item.msg_type === "image" && item.media_url) {
          const img = document.createElement("img");
          img.src = item.media_url;
          img.alt = "";
          img.loading = "lazy";
          cell.append(img);
          cell.addEventListener("click", () => openLargeAvatar(item.media_url));
        } else if (item.msg_type === "video" && item.media_url) {
          const video = document.createElement("video");
          video.src = item.media_url;
          video.preload = "metadata";
          const badge = document.createElement("span");
          badge.className = "profile-video-badge";
          badge.textContent = "▶ Видео";
          cell.append(video, badge);
          cell.addEventListener("click", () => window.open(item.media_url, "_blank", "noopener"));
        }
        grid.append(cell);
      } else if (currentTab === "links") {
        for (const href of item.links || []) {
          const row = document.createElement("a");
          row.className = "profile-link-row";
          row.href = href;
          row.target = "_blank";
          row.rel = "noopener noreferrer";
          const strong = document.createElement("strong");
          strong.textContent = href;
          const small = document.createElement("small");
          small.textContent = `${item.sender_name || "Сообщение"} · ${formatRuDate(item.created_at, true)}`;
          row.append(strong, small);
          body.append(row);
        }
      } else {
        const row = document.createElement("div");
        row.className = "profile-audio-row";
        const meta = document.createElement("small");
        meta.textContent = `${item.sender_name || "Голосовое"} · ${formatRuDate(item.created_at, true)}`;
        const audio = document.createElement("audio");
        audio.controls = true;
        audio.preload = "metadata";
        audio.src = item.media_url || "";
        row.append(meta, audio);
        body.append(row);
      }
    }
  }

  async function loadPage(append = false) {
    if (loading) return;
    loading = true;
    try {
      const query = new URLSearchParams({ tab: currentTab, limit: "30" });
      if (append && beforeId) query.set("before_id", String(beforeId));
      const data = await profileApi(`/api/chat/${chatId}/media?${query.toString()}`);
      const items = data.items || [];
      hasMore = Boolean(data.has_more);
      if (items.length) beforeId = items[items.length - 1].id;
      renderItems(items, append);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      loading = false;
    }
  }

  backdrop.querySelectorAll("[data-media-tab]").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      backdrop.querySelectorAll("[data-media-tab]").forEach((b) => b.classList.remove("is-active"));
      tabBtn.classList.add("is-active");
      currentTab = tabBtn.dataset.mediaTab;
      beforeId = null;
      hasMore = false;
      loadPage(false);
    });
  });

  body.addEventListener("scroll", () => {
    if (hasMore && !loading && body.scrollHeight - body.scrollTop - body.clientHeight < 120) {
      loadPage(true);
    }
  });

  const initialBtn = backdrop.querySelector(`[data-media-tab="${initialTab}"]`);
  if (initialBtn) {
    backdrop.querySelectorAll("[data-media-tab]").forEach((b) => b.classList.remove("is-active"));
    initialBtn.classList.add("is-active");
  }
  loadPage(false);
}

/* ================= МОДАЛКА ЖАЛОБЫ ================= */

function openReportDialog({ reportedUserId, targetTitle, messageId = null }) {
  const backdrop = document.createElement("div");
  backdrop.className = "profile-modal-backdrop is-nested";
  backdrop.innerHTML = `
    <div class="profile-dialog-card" role="dialog" aria-modal="true" aria-label="Пожаловаться">
      <header class="profile-drawer-header">
        <button type="button" class="profile-icon-btn" data-close-report aria-label="Закрыть">✕</button>
        <h3>Пожаловаться</h3>
      </header>
      <form class="profile-report-form" data-profile-report-form>
        <p class="profile-muted">Жалоба на <strong data-report-target></strong> будет передана модераторам.</p>
        <label class="profile-field">
          <span>Причина</span>
          <select name="reason" required>
            <option value="spam">Спам</option>
            <option value="abuse">Оскорбления или травля</option>
            <option value="nsfw">Неприемлемый контент</option>
            <option value="other">Другое</option>
          </select>
        </label>
        <label class="profile-field">
          <span>Комментарий (необязательно)</span>
          <textarea name="details" rows="3" maxlength="2000" placeholder="Опишите проблему..."></textarea>
        </label>
        <button type="submit" class="profile-btn is-danger">Отправить жалобу</button>
      </form>
    </div>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));
  backdrop.querySelector("[data-report-target]").textContent = targetTitle;

  const close = () => {
    backdrop.classList.remove("is-open");
    window.setTimeout(() => backdrop.remove(), 180);
  };
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop || e.target.closest("[data-close-report]")) close();
  });

  const form = backdrop.querySelector("[data-profile-report-form]");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    const fd = new FormData(form);
    try {
      await profileApi("/api/reports", {
        method: "POST",
        body: {
          reported_user_id: Number(reportedUserId),
          message_id: messageId ? Number(messageId) : null,
          reason: fd.get("reason"),
          details: fd.get("details") || null,
        },
      });
      close();
      toast("Жалоба отправлена модераторам.", "success");
    } catch (err) {
      submit.disabled = false;
      toast(err.message, "error");
    }
  });
}

/* ================= 1. ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ (WHATSAPP-СТИЛЬ) ================= */

async function openUserProfile(userId, options = {}) {
  const uid = Number(userId);
  if (!uid) return;
  const me = getCurrentAuthUser();
  if (me && Number(me.id) === uid) {
    document.querySelector("[data-settings-open]")?.click();
    return;
  }

  const key = `user:${uid}`;
  if (activeProfileModalKey === key) return;
  closeActiveProfileModal();
  activeProfileModalKey = key;

  let data;
  try {
    data = await profileApi(`/api/chat/users/${uid}/profile`);
  } catch (err) {
    if (activeProfileModalKey === key) activeProfileModalKey = null;
    toast(err.message, "error");
    return;
  }
  if (activeProfileModalKey !== key) return;

  const backdrop = document.createElement("div");
  backdrop.className = "profile-drawer-backdrop";
  activeBackdrop = backdrop;

  const isBlockedByMe = data.relationship === "blocked_by_me";
  const isBlockedMe = data.relationship === "blocked_me";
  const canFriend = data.relationship === "none";
  const isOutgoing = data.relationship === "outgoing_request";
  const isIncoming = data.relationship === "incoming_request";

  backdrop.innerHTML = `
    <aside class="profile-drawer-panel" role="dialog" aria-modal="true" aria-label="Профиль пользователя">
      <header class="profile-drawer-header">
        <button type="button" class="profile-icon-btn" data-close-profile aria-label="Закрыть">✕</button>
        <h3>Данные контакта</h3>
        ${isModeratorOrAdmin() ? `<button type="button" class="profile-mod-pill" data-open-mod-inspector>🛡 Инспектор</button>` : ""}
      </header>

      <div class="profile-drawer-scroll">
        <section class="profile-hero">
          <button type="button" class="profile-avatar-large is-clickable" data-profile-avatar title="Нажмите, чтобы увеличить"></button>
          <h4 class="profile-name" data-profile-name></h4>
          <span class="profile-handle" data-profile-handle></span>
          <span class="profile-status ${data.online ? "is-online" : ""}" data-profile-status></span>

          <div class="profile-primary-actions">
            ${!isBlockedByMe && !isBlockedMe ? `<button type="button" class="profile-btn is-primary" data-action="write">💬 Написать</button>` : ""}
            ${canFriend ? `<button type="button" class="profile-btn is-secondary" data-action="add-friend">+ В друзья</button>` : ""}
            ${isOutgoing ? `<button type="button" class="profile-btn is-secondary" disabled>Запрос отправлен</button>` : ""}
            ${isIncoming ? `<button type="button" class="profile-btn is-secondary" data-action="accept-friend">Принять заявку</button>` : ""}
          </div>
        </section>

        <section class="profile-card">
          <div class="profile-card-label">О себе</div>
          <p class="profile-bio" data-profile-bio></p>
        </section>

        ${
          data.direct_chat_id
            ? `<section class="profile-card">
                 <button type="button" class="profile-media-entry" data-open-media>
                   <span>Медиа, ссылки и голосовые</span>
                   <span>›</span>
                 </button>
                 <div class="profile-media-strip" data-media-strip></div>
               </section>`
            : ""
        }

        ${
          data.common_groups?.length
            ? `<section class="profile-card">
                 <div class="profile-card-label">Общие группы (${data.common_groups.length})</div>
                 <div class="profile-common-groups" data-common-groups></div>
               </section>`
            : ""
        }

        <section class="profile-danger-list">
          ${
            data.direct_chat_id
              ? `<button type="button" class="profile-danger-item" data-action="clear-chat">🗑 Очистить чат у себя</button>`
              : ""
          }
          ${
            !isBlockedMe
              ? `<button type="button" class="profile-danger-item" data-action="${isBlockedByMe ? "unblock" : "block"}">
                   ${isBlockedByMe ? "✓ Разблокировать пользователя" : "🚫 Заблокировать"}
                 </button>`
              : ""
          }
          <button type="button" class="profile-danger-item" data-action="report">⚠ Пожаловаться</button>
        </section>
      </div>
    </aside>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  const avatarEl = backdrop.querySelector("[data-profile-avatar]");
  renderAvatarBox(avatarEl, { title: data.display_name, avatarUrl: data.avatar_url });
  avatarEl.addEventListener("click", () => openLargeAvatar(data.avatar_url, data.display_name));

  backdrop.querySelector("[data-profile-name]").textContent = data.display_name;
  backdrop.querySelector("[data-profile-handle]").textContent = `@${data.username} · #${data.public_id}`;
  backdrop.querySelector("[data-profile-status]").textContent = data.online_status;

  const bioEl = backdrop.querySelector("[data-profile-bio]");
  if (data.bio) {
    bioEl.textContent = data.bio;
  } else {
    bioEl.classList.add("is-empty");
    bioEl.textContent = "Информация «О себе» не заполнена";
  }

  // Превью медиа в личке
  const strip = backdrop.querySelector("[data-media-strip]");
  if (strip && data.direct_chat_id) {
    const preview = (data.media_preview || []).slice(0, 4);
    if (!preview.length) {
      strip.remove();
    } else {
      for (const item of preview) {
        const thumb = document.createElement("button");
        thumb.type = "button";
        thumb.className = "profile-media-thumb";
        if (item.msg_type === "image" && item.media_url) {
          const img = document.createElement("img");
          img.src = item.media_url;
          img.alt = "";
          thumb.append(img);
        } else {
          thumb.textContent = "▶";
        }
        thumb.addEventListener("click", () => openChatMediaGallery(data.direct_chat_id, data.display_name, "media"));
        strip.append(thumb);
      }
    }
    backdrop.querySelector("[data-open-media]")?.addEventListener("click", () => {
      openChatMediaGallery(data.direct_chat_id, data.display_name, "media");
    });
  }

  // Общие группы
  const groupsBox = backdrop.querySelector("[data-common-groups]");
  if (groupsBox && data.common_groups?.length) {
    for (const grp of data.common_groups) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "profile-group-row";
      const av = document.createElement("span");
      av.className = "chat-avatar is-group";
      renderAvatarBox(av, { title: grp.title, avatarUrl: grp.avatar_url, isGroup: true });
      const info = document.createElement("div");
      info.className = "profile-group-row-info";
      const strong = document.createElement("strong");
      strong.textContent = grp.title;
      const small = document.createElement("small");
      small.textContent = pluralMembers(grp.member_count);
      info.append(strong, small);
      row.append(av, info);
      row.addEventListener("click", () => {
        closeActiveProfileModal();
        openGroupProfile(grp.id);
      });
      groupsBox.append(row);
    }
  }

  backdrop.querySelector("[data-open-mod-inspector]")?.addEventListener("click", () => {
    closeActiveProfileModal();
    openModeratorInspector(uid);
  });

  backdrop.addEventListener("click", async (e) => {
    if (e.target === backdrop || e.target.closest("[data-close-profile]")) {
      closeActiveProfileModal();
      return;
    }
    const actionBtn = e.target.closest("[data-action]");
    if (!actionBtn) return;
    const action = actionBtn.dataset.action;
    actionBtn.disabled = true;
    try {
      if (action === "write") {
        closeActiveProfileModal();
        await window.PulseChat?.openDirectChat?.(uid);
      } else if (action === "add-friend") {
        const res = await profileApi("/api/social/friends/request", {
          method: "POST",
          body: { target_user_id: uid },
        });
        toast(res.message || "Заявка отправлена.", "success");
        actionBtn.textContent = "Запрос отправлен";
      } else if (action === "accept-friend" && data.friend_request_id) {
        const res = await profileApi("/api/social/friends/respond", {
          method: "POST",
          body: { request_id: data.friend_request_id, action: "accept" },
        });
        toast(res.message || "Теперь вы друзья.", "success");
        actionBtn.remove();
      } else if (action === "clear-chat" && data.direct_chat_id) {
        if (!window.confirm("Очистить всю историю переписки для себя? У собеседника сообщения останутся.")) {
          actionBtn.disabled = false;
          return;
        }
        await profileApi(`/api/chat/${data.direct_chat_id}/clear`, { method: "POST" });
        toast("Чат очищен у вас.", "success");
        closeActiveProfileModal();
      } else if (action === "block") {
        const res = await profileApi(`/api/social/block/${uid}`, { method: "POST" });
        toast(res.message || "Пользователь заблокирован.", "success");
        closeActiveProfileModal();
      } else if (action === "unblock") {
        const res = await profileApi(`/api/social/block/${uid}`, { method: "DELETE" });
        toast(res.message || "Пользователь разблокирован.", "success");
        closeActiveProfileModal();
      } else if (action === "report") {
        actionBtn.disabled = false;
        openReportDialog({
          reportedUserId: uid,
          targetTitle: `${data.display_name} (@${data.username})`,
        });
      }
    } catch (err) {
      actionBtn.disabled = false;
      toast(err.message, "error");
    }
  });
}

/* ================= 2. ПРОФИЛЬ ГРУППЫ (С ПРАВАМИ ПО РОЛЯМ И ЗАМОРОЗКОЙ) ================= */

async function openGroupProfile(chatId) {
  const gid = Number(chatId);
  if (!gid) return;
  const key = `group:${gid}`;
  if (activeProfileModalKey === key) return;
  closeActiveProfileModal();
  activeProfileModalKey = key;

  let info;
  let membersData;
  try {
    [info, membersData] = await Promise.all([
      profileApi(`/api/chat/${gid}/info`),
      profileApi(`/api/chat/${gid}/members`),
    ]);
  } catch (err) {
    if (activeProfileModalKey === key) activeProfileModalKey = null;
    toast(err.message, "error");
    return;
  }
  if (activeProfileModalKey !== key) return;

  const me = getCurrentAuthUser();
  const currentUserId = me?.id;
  let members = membersData.members || [];
  const isMember = info.is_member !== false;
  const canManage = isMember && (info.my_role === "owner" || info.my_role === "admin");

  const backdrop = document.createElement("div");
  backdrop.className = "profile-drawer-backdrop";
  activeBackdrop = backdrop;

  backdrop.innerHTML = `
    <aside class="profile-drawer-panel" role="dialog" aria-modal="true" aria-label="Данные группы">
      <header class="profile-drawer-header">
        <button type="button" class="profile-icon-btn" data-close-profile aria-label="Закрыть">✕</button>
        <h3>Данные группы</h3>
      </header>

      <div class="profile-drawer-scroll">
        ${
          !isMember
            ? `<div class="profile-frozen-banner">Вы вышли из группы${info.left_at ? ` (${formatRuDate(info.left_at, true)})` : ""}. Показаны данные на момент выхода.</div>`
            : ""
        }

        <section class="profile-hero">
          <button type="button" class="profile-avatar-large is-group is-clickable" data-group-avatar title="Нажмите, чтобы увеличить"></button>
          ${
            canManage
              ? `<button type="button" class="profile-subtle-btn" data-change-group-avatar>📷 Сменить фото</button>
                 <input type="file" accept="image/jpeg,image/png,image/webp,image/gif" data-group-avatar-file hidden>`
              : ""
          }
          <h4 class="profile-name" data-group-title></h4>
          <span class="profile-handle" data-group-count></span>
        </section>

        <section class="profile-card">
          <div class="profile-card-head">
            <span class="profile-card-label">Описание</span>
            ${canManage ? `<button type="button" class="profile-link-btn" data-toggle-edit-group>✎ Изменить</button>` : ""}
          </div>
          <p class="profile-bio" data-group-desc></p>
          ${
            canManage
              ? `<form class="profile-edit-form" data-group-edit-form hidden>
                   <label class="profile-field"><span>Название группы</span>
                     <input type="text" data-edit-title maxlength="120">
                   </label>
                   <label class="profile-field"><span>Описание</span>
                     <textarea data-edit-desc rows="3" maxlength="300"></textarea>
                   </label>
                   <div class="profile-edit-actions">
                     <button type="button" class="profile-btn is-secondary" data-cancel-edit>Отмена</button>
                     <button type="submit" class="profile-btn is-primary">Сохранить</button>
                   </div>
                 </form>`
              : ""
          }
        </section>

        <section class="profile-card">
          <button type="button" class="profile-media-entry" data-open-group-media>
            <span>Медиа, ссылки и голосовые</span>
            <span>›</span>
          </button>
          <div class="profile-media-strip" data-group-media-strip></div>
        </section>

        <section class="profile-card">
          <div class="profile-card-head">
            <span class="profile-card-label" data-members-label></span>
          </div>
          ${
            canManage
              ? `<div class="profile-add-member">
                   <input type="search" data-add-member-input placeholder="+ Добавить участника по @username или имени...">
                   <div class="profile-add-results" data-add-member-results hidden></div>
                 </div>`
              : ""
          }
          <div class="profile-members-list" data-group-members></div>
        </section>

        <div class="profile-created-footnote">
          Группа создана ${formatRuDate(info.created_at)}
        </div>

        <section class="profile-danger-list">
          ${
            isMember
              ? `${info.owner_id && info.owner_id !== currentUserId ? `<button type="button" class="profile-danger-item" data-report-group>⚠ Пожаловаться на группу</button>` : ""}
                 <button type="button" class="profile-danger-item" data-leave-group>🚪 Выйти из группы</button>`
              : `<button type="button" class="profile-danger-item" data-delete-group-chat>🗑 Удалить чат у себя</button>`
          }
        </section>
      </div>
    </aside>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  const avatarEl = backdrop.querySelector("[data-group-avatar]");
  renderAvatarBox(avatarEl, { title: info.title, avatarUrl: info.avatar_url, isGroup: true });
  avatarEl.addEventListener("click", () => openLargeAvatar(info.avatar_url, info.title || "Группа"));

  const titleEl = backdrop.querySelector("[data-group-title]");
  const countEl = backdrop.querySelector("[data-group-count]");
  const descEl = backdrop.querySelector("[data-group-desc]");
  titleEl.textContent = info.title || "Группа";
  countEl.textContent = `Группа · ${pluralMembers(info.member_count)}`;
  if (info.description) {
    descEl.textContent = info.description;
  } else {
    descEl.classList.add("is-empty");
    descEl.textContent = "Описание группы не добавлено";
  }

  // Превью медиа группы
  const strip = backdrop.querySelector("[data-group-media-strip]");
  const preview = (info.media_preview || []).slice(0, 4);
  if (!preview.length) {
    strip?.remove();
  } else {
    for (const item of preview) {
      const thumb = document.createElement("button");
      thumb.type = "button";
      thumb.className = "profile-media-thumb";
      if (item.msg_type === "image" && item.media_url) {
        const img = document.createElement("img");
        img.src = item.media_url;
        img.alt = "";
        thumb.append(img);
      } else {
        thumb.textContent = "▶";
      }
      thumb.addEventListener("click", () => openChatMediaGallery(gid, info.title, "media"));
      strip.append(thumb);
    }
  }
  backdrop.querySelector("[data-open-group-media]")?.addEventListener("click", () => {
    openChatMediaGallery(gid, info.title, "media");
  });

  // Рендер участников (роли отображаются СТРОГО внутри группы)
  const membersList = backdrop.querySelector("[data-group-members]");
  const membersLabel = backdrop.querySelector("[data-members-label]");

  function renderMembers() {
    membersLabel.textContent = `Участники (${members.length})`;
    countEl.textContent = `Группа · ${pluralMembers(members.length)}`;
    membersList.replaceChildren();
    const order = { owner: 0, admin: 1, member: 2 };
    const sorted = [...members].sort((a, b) => (order[a.role] ?? 9) - (order[b.role] ?? 9));

    for (const item of sorted) {
      const row = document.createElement("div");
      row.className = "profile-member-row";

      const left = document.createElement("button");
      left.type = "button";
      left.className = "profile-member-main";
      const av = document.createElement("span");
      av.className = "chat-avatar";
      renderAvatarBox(av, { title: item.user.display_name, avatarUrl: item.user.avatar_url });
      const meta = document.createElement("div");
      meta.className = "profile-member-meta";
      const name = document.createElement("strong");
      name.textContent = item.user.id === currentUserId
        ? `${item.user.display_name} (Вы)`
        : item.user.display_name;
      const sub = document.createElement("small");
      sub.textContent = `@${item.user.username}${isMember && item.online ? " · в сети" : ""}`;
      meta.append(name, sub);
      left.append(av, meta);
      left.addEventListener("click", () => {
        if (item.user.id === currentUserId) return;
        closeActiveProfileModal();
        openUserProfile(item.user.id, { chatId: gid });
      });
      row.append(left);

      const controls = document.createElement("div");
      controls.className = "profile-member-controls";
      if (item.role === "owner") {
        const badge = document.createElement("span");
        badge.className = "chat-role-badge is-owner";
        badge.textContent = "Владелец";
        controls.append(badge);
      } else if (canManage && item.user.id !== currentUserId) {
        const select = document.createElement("select");
        select.className = "chat-role-select";
        select.innerHTML = `<option value="member">Участник</option><option value="admin">Админ</option>`;
        select.value = item.role;
        select.addEventListener("change", async () => {
          const prev = item.role;
          select.disabled = true;
          try {
            const res = await profileApi(`/api/chat/${gid}/members/${item.user.id}/role`, {
              method: "PATCH",
              body: { role: select.value },
            });
            members = res.members || members;
            renderMembers();
            toast("Роль в группе обновлена.", "success");
          } catch (err) {
            select.value = prev;
            select.disabled = false;
            toast(err.message, "error");
          }
        });
        controls.append(select);
      } else if (item.role === "admin") {
        const badge = document.createElement("span");
        badge.className = "chat-role-badge";
        badge.textContent = "Админ";
        controls.append(badge);
      }

      if (canManage && item.user.id !== currentUserId && item.role !== "owner") {
        const kick = document.createElement("button");
        kick.type = "button";
        kick.className = "chat-kick-icon-btn";
        kick.textContent = "✕";
        kick.title = "Исключить";
        kick.addEventListener("click", async () => {
          kick.disabled = true;
          try {
            await profileApi(`/api/chat/${gid}/members/${item.user.id}`, { method: "DELETE" });
            members = members.filter((m) => m.user.id !== item.user.id);
            renderMembers();
            window.PulseChat?.refreshChats?.();
          } catch (err) {
            kick.disabled = false;
            toast(err.message, "error");
          }
        });
        controls.append(kick);
      }

      row.append(controls);
      membersList.append(row);
    }
  }

  if (canManage) {
    const avatarBtn = backdrop.querySelector("[data-change-group-avatar]");
    const avatarInput = backdrop.querySelector("[data-group-avatar-file]");
    avatarBtn?.addEventListener("click", () => avatarInput?.click());
    avatarInput?.addEventListener("change", async () => {
      const file = avatarInput.files?.[0];
      if (!file) return;
      avatarBtn.disabled = true;
      try {
        const fd = new FormData();
        fd.append("file", file);
        fd.append("kind", "image");
        const uploaded = await profileApi("/api/media/upload", { method: "POST", body: fd });
        const res = await profileApi(`/api/chat/${gid}`, {
          method: "PATCH",
          body: { avatar_url: uploaded.media_url },
        });
        if (res.chat) {
          info.avatar_url = res.chat.avatar_url;
          renderAvatarBox(avatarEl, { title: info.title, avatarUrl: info.avatar_url, isGroup: true });
          window.PulseChat?.refreshChats?.();
        }
        toast("Фото группы обновлено.", "success");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        avatarInput.value = "";
        avatarBtn.disabled = false;
      }
    });

    const toggleEdit = backdrop.querySelector("[data-toggle-edit-group]");
    const editForm = backdrop.querySelector("[data-group-edit-form]");
    const titleField = backdrop.querySelector("[data-edit-title]");
    const descField = backdrop.querySelector("[data-edit-desc]");
    titleField.value = info.title || "";
    descField.value = info.description || "";

    toggleEdit?.addEventListener("click", () => {
      const opening = editForm.hidden;
      editForm.hidden = !opening;
      descEl.hidden = opening;
      toggleEdit.textContent = opening ? "Закрыть" : "✎ Изменить";
    });
    backdrop.querySelector("[data-cancel-edit]")?.addEventListener("click", () => {
      editForm.hidden = true;
      descEl.hidden = false;
      toggleEdit.textContent = "✎ Изменить";
    });
    editForm?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await profileApi(`/api/chat/${gid}`, {
          method: "PATCH",
          body: { title: titleField.value.trim(), description: descField.value.trim() },
        });
        if (res.chat) {
          info.title = res.chat.title;
          info.description = res.chat.description;
          titleEl.textContent = info.title || "Группа";
          descEl.classList.toggle("is-empty", !info.description);
          descEl.textContent = info.description || "Описание группы не добавлено";
          window.PulseChat?.refreshChats?.();
        }
        editForm.hidden = true;
        descEl.hidden = false;
        toggleEdit.textContent = "✎ Изменить";
        toast("Изменения сохранены.", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    const addInput = backdrop.querySelector("[data-add-member-input]");
    const addResults = backdrop.querySelector("[data-add-member-results]");
    let searchTimer = null;
    addInput?.addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      const q = addInput.value.trim().replace(/^@/, "");
      if (!q) {
        addResults.hidden = true;
        addResults.replaceChildren();
        return;
      }
      searchTimer = window.setTimeout(async () => {
        try {
          const found = await profileApi(`/api/social/search?q=${encodeURIComponent(q)}`);
          const list = Array.isArray(found) ? found : (found.users || []);
          const existing = new Set(members.map((m) => m.user.id));
          const candidates = list.filter((u) => !existing.has(u.id));
          addResults.hidden = false;
          addResults.replaceChildren();
          for (const candidate of candidates) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "profile-add-candidate";
            btn.textContent = `+ ${candidate.display_name} (@${candidate.username})`;
            btn.addEventListener("click", async () => {
              btn.disabled = true;
              try {
                const updated = await profileApi(`/api/chat/${gid}/members`, {
                  method: "POST",
                  body: { user_ids: [candidate.id] },
                });
                members = updated.members || members;
                addInput.value = "";
                addResults.hidden = true;
                renderMembers();
                window.PulseChat?.refreshChats?.();
              } catch (err) {
                btn.disabled = false;
                toast(err.message, "error");
              }
            });
            addResults.append(btn);
          }
        } catch {
          // Игнорируем промежуточные ошибки
        }
      }, 250);
    });
  }

  backdrop.querySelector("[data-report-group]")?.addEventListener("click", () => {
    if (!info.owner_id) return;
    openReportDialog({
      reportedUserId: info.owner_id,
      targetTitle: `группу «${info.title || "Группа"}»`,
    });
  });

  backdrop.querySelector("[data-leave-group]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await profileApi(`/api/chat/${gid}/members/${currentUserId}`, { method: "DELETE" });
      if (window.confirm("Вы вышли из группы. Также очистить историю сообщений у себя?")) {
        await profileApi(`/api/chat/${gid}/clear`, { method: "POST" });
      }
      closeActiveProfileModal();
      window.PulseChat?.refreshChats?.();
    } catch (err) {
      btn.disabled = false;
      toast(err.message, "error");
    }
  });

  backdrop.querySelector("[data-delete-group-chat]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await profileApi(`/api/chat/${gid}/clear`, { method: "POST" });
      toast("История чата очищена у вас.", "success");
      closeActiveProfileModal();
      window.PulseChat?.refreshChats?.();
    } catch (err) {
      btn.disabled = false;
      toast(err.message, "error");
    }
  });

  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop || e.target.closest("[data-close-profile]")) {
      closeActiveProfileModal();
    }
  });

  renderMembers();
}

/* ================= 3. ИНСПЕКТОР МОДЕРАТОРА / АДМИНА (2-КОЛОНОЧНЫЙ DESKTOP GUI) ================= */

async function openModeratorInspector(userId) {
  const uid = Number(userId);
  if (!uid || !isModeratorOrAdmin()) return;

  const key = `mod-inspect:${uid}`;
  if (activeProfileModalKey === key) return;
  closeActiveProfileModal();
  activeProfileModalKey = key;

  let dossier;
  try {
    dossier = await profileApi(`/api/admin/users/${uid}/inspect`);
  } catch (err) {
    if (activeProfileModalKey === key) activeProfileModalKey = null;
    toast(err.message, "error");
    return;
  }
  if (activeProfileModalKey !== key) return;

  const u = dossier.user;
  const me = getCurrentAuthUser();
  const canChangeRole = ["admin", "superadmin"].includes(me?.global_role) && u.global_role !== "superadmin";

  const backdrop = document.createElement("div");
  backdrop.className = "profile-modal-backdrop";
  activeBackdrop = backdrop;

  backdrop.innerHTML = `
    <div class="mod-inspector-modal" role="dialog" aria-modal="true" aria-label="Инспектор пользователя">
      <header class="profile-drawer-header">
        <button type="button" class="profile-icon-btn" data-close-profile aria-label="Закрыть">✕</button>
        <div>
          <h3>Инспектор безопасности · @${u.username}</h3>
          <small>Публичный ID #${u.public_id} · Внутренний ID ${u.id}</small>
        </div>
      </header>

      <div class="mod-inspector-grid">
        <section class="mod-inspector-left">
          <div class="profile-hero">
            <button type="button" class="profile-avatar-large is-clickable" data-mod-avatar></button>
            ${dossier.avatar_url ? `<button type="button" class="profile-subtle-btn" data-mod-reset-avatar>Сбросить аватар</button>` : ""}
            <h4 class="profile-name">${u.display_name}</h4>
            <span class="profile-handle">${u.email}</span>
            <span class="profile-status ${dossier.online ? "is-online" : ""}">
              ${dossier.online ? "В сети" : `Был(а): ${formatRuDate(dossier.last_seen_at, true)}`}
            </span>
          </div>

          <div class="profile-card">
            <div class="profile-card-label">Состояние аккаунта</div>
            <div class="mod-kv"><span>Регистрация:</span><strong>${formatRuDate(dossier.created_at, true)}</strong></div>
            <div class="mod-kv"><span>Статус:</span><strong>${u.is_banned ? (u.banned_until ? `Бан до ${formatRuDate(u.banned_until, true)}` : "Бан навсегда") : "Активен"}</strong></div>
            ${u.ban_reason ? `<div class="mod-kv"><span>Причина бана:</span><strong>${u.ban_reason}</strong></div>` : ""}
            ${
              canChangeRole
                ? `<label class="profile-field"><span>Системная роль</span>
                     <select data-mod-role-select>
                       <option value="user">Пользователь</option>
                       <option value="moderator">Модератор</option>
                       <option value="admin">Администратор</option>
                     </select>
                   </label>`
                : `<div class="mod-kv"><span>Роль:</span><strong>${u.global_role}</strong></div>`
            }
          </div>

          <div class="mod-stats-row">
            <div class="mod-stat"><strong>${dossier.total_reports}</strong><span>Всего жалоб</span></div>
            <div class="mod-stat is-warn"><strong>${dossier.open_reports}</strong><span>Открытых</span></div>
            <div class="mod-stat is-danger"><strong>${dossier.resolved_reports}</strong><span>Подтверждено</span></div>
          </div>

          <div class="profile-card">
            <div class="profile-card-label">Быстрые санкции</div>
            <input type="text" class="mod-reason-input" data-mod-ban-reason placeholder="Причина санкции (обязательно для бана)">
            <div class="mod-sanction-buttons">
              ${
                u.is_banned
                  ? `<button type="button" class="profile-btn is-primary" data-mod-unban>Снять бан</button>`
                  : `<button type="button" class="profile-btn is-danger" data-mod-ban="24h">Бан 24 ч</button>
                     <button type="button" class="profile-btn is-danger" data-mod-ban="7d">Бан 7 дн.</button>
                     <button type="button" class="profile-btn is-danger" data-mod-ban="permanent">Бан навсегда</button>`
              }
            </div>
          </div>
        </section>

        <section class="mod-inspector-right">
          <div class="profile-card">
            <div class="profile-card-label">Жалобы на пользователя (${dossier.reports.length})</div>
            <div class="mod-scroll-list" data-mod-reports></div>
          </div>

          <div class="profile-card">
            <div class="profile-card-label">Журнал модерации по аккаунту (${dossier.audit_entries.length})</div>
            <div class="mod-scroll-list" data-mod-audit></div>
          </div>
        </section>
      </div>
    </div>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  const avEl = backdrop.querySelector("[data-mod-avatar]");
  renderAvatarBox(avEl, { title: u.display_name, avatarUrl: dossier.avatar_url });
  avEl.addEventListener("click", () => openLargeAvatar(dossier.avatar_url, u.display_name));

  const roleSelect = backdrop.querySelector("[data-mod-role-select]");
  if (roleSelect) {
    roleSelect.value = u.global_role;
    roleSelect.addEventListener("change", async () => {
      try {
        await profileApi(`/api/admin/users/${uid}/role`, {
          method: "PATCH",
          body: { role: roleSelect.value },
        });
        toast("Роль обновлена.", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // Жалобы на пользователя
  const reportsBox = backdrop.querySelector("[data-mod-reports]");
  if (!dossier.reports.length) {
    reportsBox.innerHTML = `<div class="profile-empty">Жалоб на этого пользователя нет.</div>`;
  } else {
    for (const rep of dossier.reports) {
      const card = document.createElement("div");
      card.className = "mod-log-item";
      const head = document.createElement("div");
      head.className = "mod-log-head";
      head.textContent = `Жалоба #${rep.id} от @${rep.reporter_username} · ${rep.reason} (${rep.status})`;
      const time = document.createElement("small");
      time.textContent = formatRuDate(rep.created_at, true);
      card.append(head, time);
      if (rep.message_snapshot?.content) {
        const quote = document.createElement("blockquote");
        quote.className = "mod-quote";
        quote.textContent = rep.message_snapshot.content;
        card.append(quote);
      }
      if (rep.details) {
        const details = document.createElement("p");
        details.textContent = rep.details;
        card.append(details);
      }
      reportsBox.append(card);
    }
  }

  // Аудит
  const auditBox = backdrop.querySelector("[data-mod-audit]");
  if (!dossier.audit_entries.length) {
    auditBox.innerHTML = `<div class="profile-empty">Записей в журнале аудита нет.</div>`;
  } else {
    for (const entry of dossier.audit_entries) {
      const row = document.createElement("div");
      row.className = "mod-log-item";
      row.textContent = `${formatRuDate(entry.created_at, true)} · @${entry.actor_username} → ${entry.action}`;
      auditBox.append(row);
    }
  }

  backdrop.addEventListener("click", async (e) => {
    if (e.target === backdrop || e.target.closest("[data-close-profile]")) {
      closeActiveProfileModal();
      return;
    }
    if (e.target.closest("[data-mod-reset-avatar]")) {
      try {
        await profileApi(`/api/admin/users/${uid}/reset-avatar`, { method: "POST" });
        toast("Аватар сброшен.", "success");
        closeActiveProfileModal();
        openModeratorInspector(uid);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }
    if (e.target.closest("[data-mod-unban]")) {
      try {
        await profileApi(`/api/admin/users/${uid}/unban`, { method: "POST" });
        toast("Бан снят.", "success");
        closeActiveProfileModal();
        openModeratorInspector(uid);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }
    const banBtn = e.target.closest("[data-mod-ban]");
    if (banBtn) {
      const reason = backdrop.querySelector("[data-mod-ban-reason]")?.value.trim() || "Нарушение правил сообщества";
      try {
        await profileApi(`/api/admin/users/${uid}/ban`, {
          method: "POST",
          body: { duration: banBtn.dataset.modBan, reason },
        });
        toast("Пользователь заблокирован.", "success");
        closeActiveProfileModal();
        openModeratorInspector(uid);
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && activeBackdrop) {
    closeActiveProfileModal();
  }
});

window.PulseProfile = {
  openUser: openUserProfile,
  openGroup: openGroupProfile,
  openModeratorInspector,
  close: closeActiveProfileModal,
};