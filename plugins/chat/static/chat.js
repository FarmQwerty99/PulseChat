const CHAT_TOKEN_KEY = "pulsechat_access_token";
const PAGE_SIZE = 50;

let chatRoot = null;
let listRoot = null;
let chatItems = [];
let currentUserId = null;
let activeChat = null;
let messages = [];
const chatHistoryCache = new Map();
const chatListCache = new Map();
const chatListRequests = new Map();
let activeHasMore = false;
let chatOpenSequence = 0;
let socket = null;
let socketToken = null;
let typingTimer = null;
let typingIdleTimer = null;
let typingUsers = new Map(); // user_id -> { name, timeout }
let lastInputLength = 0;
let replyTarget = null;
let editingMessageId = null;
let tokenPoll = null;
let chatListRefreshTimer = null;
let openMessageMenu = null;
let openMessageMenuTrigger = null;
let messageMenuCloseTimer = null;
let closingMessageMenu = null;

function getToken() {
  try {
    return localStorage.getItem(CHAT_TOKEN_KEY) || sessionStorage.getItem(CHAT_TOKEN_KEY);
  } catch {
    try {
      return sessionStorage.getItem(CHAT_TOKEN_KEY);
    } catch {
      return null;
    }
  }
}

async function api(path, { method = "GET", body, signal } = {}) {
  const token = getToken();
  if (!token) throw new Error("Войдите в аккаунт, чтобы открыть чаты.");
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

function showError(error) {
  window.PulseCore.showToast({
    message: error instanceof Error ? error.message : "Не удалось выполнить операцию.",
    type: "error",
  });
}

function avatar(user, isAi = false) {
  const element = document.createElement("span");
  element.className = `chat-avatar${isAi ? " is-ai" : ""}`;
  if (isAi) {
    element.textContent = "✦";
    return element;
  }
  if (user?.avatar_url) {
    const image = document.createElement("img");
    image.src = user.avatar_url;
    image.alt = "";
    image.loading = "lazy";
    image.addEventListener("error", () => {
      image.remove();
      element.textContent = (user.display_name || user.username || "?").slice(0, 1).toUpperCase();
    }, { once: true });
    element.append(image);
  } else {
    element.textContent = (user?.display_name || user?.username || "?").slice(0, 1).toUpperCase();
  }
  return element;
}

function registerViews() {
  window.PulseCore.registerSlot(
    "chat-list-container",
    `<div class="chat-list-plugin" data-chat-list aria-live="polite"></div>`,
    { order: 10 },
  );
  window.PulseCore.registerSlot(
    "main-workspace",
    `<section class="chat-shell" data-chat-shell aria-label="Переписка">
      <div class="chat-empty-state" data-chat-empty>
        <span class="chat-empty-mark" aria-hidden="true">✦</span>
        <h2>Выберите беседу</h2>
        <p>Выберите беседу, чтобы увидеть сообщения.</p>
      </div>
      <header class="chat-header" data-chat-header hidden>
        <button type="button" class="chat-back-button" data-chat-action="back-to-list" aria-label="Назад к списку чатов">←</button>
        <div class="chat-header-user" data-chat-header-user></div>
        <div class="chat-header-actions">
          <span class="chat-header-status" data-chat-status></span>
          <button type="button" class="chat-clear-ai" data-chat-clear-ai data-network-mutation hidden>Очистить историю</button>
        </div>
      </header>
      <button type="button" class="chat-load-older" data-chat-load-older hidden>Загрузить предыдущие сообщения</button>
      <div class="chat-messages" data-chat-messages aria-live="polite"></div>
      <div class="chat-typing-indicator" data-chat-typing hidden></div>
      <div class="chat-reply-preview" data-chat-reply hidden></div>
      <form class="chat-composer" data-chat-form hidden>
        <label class="chat-composer-field">
          <span class="sr-only">Сообщение</span>
          <textarea data-chat-input rows="1" maxlength="10000" placeholder="Напишите сообщение..." aria-label="Сообщение"></textarea>
        </label>
        <button type="submit" class="chat-send-button" data-network-mutation aria-label="Отправить сообщение">↑</button>
      </form>
    </section>`,
    { order: 10 },
  );
  chatRoot = document.querySelector("[data-chat-shell]");
  listRoot = document.querySelector("[data-chat-list]");
  const tools = document.querySelector('[data-slot="chat-input-tools"]');
  if (tools && chatRoot) {
    chatRoot.querySelector(".chat-composer").append(tools);
  }
  bindUI();
  
}

function bindUI() {
  listRoot?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-chat-id]");
    if (!item) return;
    const chat = chatItems.find((candidate) => candidate.id === Number(item.dataset.chatId));
    if (chat) openChat(chat).catch(showError);
    
  });
  chatRoot?.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-chat-menu-trigger]");
    if (trigger) {
      event.preventDefault();
      event.stopPropagation();
      const row = trigger.closest(".chat-message-row");
      const menu = row?.querySelector(".chat-message-actions");
      if (menu === openMessageMenu) closeMessageMenu();
      else if (row && menu) openMessageActions(menu, trigger, row);
      return;
      }
    

    const actionMenu = event.target.closest(".chat-message-actions");
    if (actionMenu && event.target.closest("[data-admin-report]")) {
      closeMessageMenu();
      return;
    }
    const button = event.target.closest("[data-chat-action]");
    if (!button) return;
    closeMessageMenu();
    const action = button.dataset.chatAction;
    if (action === "reply") {
      setReplyTarget(Number(button.dataset.messageId));
    } else if (action === "edit") {
      editMessage(Number(button.dataset.messageId)).catch(showError);
    } else if (action === "delete-me") {
      deleteMessage(Number(button.dataset.messageId), "me").catch(showError);
    } else if (action === "delete-all") {
      deleteMessage(Number(button.dataset.messageId), "all").catch(showError);
    } else if (action === "dismiss-reply") {
      setReplyTarget(null);
    } else if (action === "clear-ai") {
      clearAiHistory().catch(showError);
    } else if (action === "load-older") {
      loadOlderMessages().catch(showError);
    } else if (action === "back-to-list") {
      document.body.classList.remove("mobile-chat-open");
      activeChat = null;
      renderChatList();
    }
  });
  chatRoot?.addEventListener("contextmenu", (event) => {
    const row = event.target.closest(".chat-message-row");
    const menu = row?.querySelector(".chat-message-actions");
    const trigger = row?.querySelector("[data-chat-menu-trigger]");
    if (!row || !menu || !trigger) return;
    event.preventDefault();
    openMessageActions(menu, trigger, row);
  });
  document.addEventListener("click", (event) => {
    if (
      openMessageMenu &&
      !openMessageMenu.contains(event.target) &&
      !openMessageMenuTrigger?.contains(event.target)
    ) {
      closeMessageMenu();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeMessageMenu();
  });
  chatRoot?.querySelector("[data-chat-messages]")?.addEventListener(
    "scroll",
    () => closeMessageMenu(),
    { passive: true },
  );
  window.addEventListener("resize", () => closeMessageMenu(), { passive: true });

  chatRoot?.querySelector("[data-chat-form]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    sendCurrentMessage().catch(showError);
  });
  const input = chatRoot?.querySelector("[data-chat-input]");
  input?.addEventListener("input", () => {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
    const len = input.value.length;
    if (len > 0 && lastInputLength === 0) {
      sendTyping();
    } else if (len === 0 && lastInputLength > 0) {
      stopTyping();
    }
    lastInputLength = len;
  });
  input?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      chatRoot.querySelector("[data-chat-form]").requestSubmit();
    }
  });
}

function positionMessageMenu(menu, row) {
  const container = chatRoot?.querySelector("[data-chat-messages]");
  const anchor = row.querySelector(".chat-message-bubble, .chat-sticker-wrap");
  if (!container || !anchor) return;

  const rowRect = row.getBoundingClientRect();
  const anchorRect = anchor.getBoundingClientRect();
  const containerRect = container.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const padding = 8;
  const leftBound = Math.max(padding, containerRect.left + padding);
  const rightBound = Math.min(window.innerWidth - padding, containerRect.right - padding);
  const topBound = Math.max(padding, containerRect.top + padding);
  const bottomBound = Math.min(window.innerHeight - padding, containerRect.bottom - padding);
  const belowTop = anchorRect.bottom + padding;
  const aboveTop = anchorRect.top - menuRect.height - padding;
  const top =
    belowTop + menuRect.height <= bottomBound || aboveTop < topBound
      ? Math.min(belowTop, bottomBound - menuRect.height)
      : aboveTop;
  const preferredLeft = row.classList.contains("is-mine")
    ? anchorRect.right - menuRect.width
    : anchorRect.left;
  const left = Math.max(
    leftBound,
    Math.min(preferredLeft, rightBound - menuRect.width),
  );
  menu.style.left = `${left - rowRect.left}px`;
  menu.style.top = `${top - rowRect.top}px`;
  menu.style.transformOrigin =
    `${top < anchorRect.top ? "bottom" : "top"} ${row.classList.contains("is-mine") ? "right" : "left"}`;
}

function closeMessageMenu(immediate = false) {
  if (messageMenuCloseTimer) {
    window.clearTimeout(messageMenuCloseTimer);
    messageMenuCloseTimer = null;
  }
  if (closingMessageMenu) {
    closingMessageMenu.hidden = true;
    closingMessageMenu = null;
  }
  if (!openMessageMenu) return;
  const menu = openMessageMenu;
  openMessageMenu = null;
  openMessageMenuTrigger?.setAttribute("aria-expanded", "false");
  openMessageMenuTrigger = null;
  menu.classList.remove("is-open");
  if (immediate) {
    menu.hidden = true;
    return;
  }
  closingMessageMenu = menu;
  messageMenuCloseTimer = window.setTimeout(() => {
    menu.hidden = true;
    closingMessageMenu = null;
    messageMenuCloseTimer = null;
  }, 170);
}

function openMessageActions(menu, trigger, row) {
  closeMessageMenu(true);
  menu.hidden = false;
  openMessageMenu = menu;
  openMessageMenuTrigger = trigger;
  trigger.setAttribute("aria-expanded", "true");
  positionMessageMenu(menu, row);
  window.requestAnimationFrame(() => {
    if (openMessageMenu === menu) menu.classList.add("is-open");
  });
}

function formatTime(dateString) {
  const date = new Date(dateString);
  return Number.isNaN(date.getTime())
    ? ""
    : new Intl.DateTimeFormat("ru", { hour: "2-digit", minute: "2-digit" }).format(date);
}

function renderChatList() {
  if (!listRoot) return;
  listRoot.replaceChildren();
  if (!chatItems.length) {
    const empty = document.createElement("div");
    empty.className = "chat-list-empty";
    empty.textContent = "Найдите друзей, чтобы начать общение";
    listRoot.append(empty);
    return;
  }
  for (const chat of chatItems) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `chat-list-item${activeChat?.id === chat.id ? " is-active" : ""}`;
    button.dataset.chatId = String(chat.id);
    button.append(avatar(chat.peer, chat.type === "ai_personal"));

    const content = document.createElement("span");
    content.className = "chat-list-copy";
    const heading = document.createElement("span");
    heading.className = "chat-list-heading";
    const title = document.createElement("strong");
    title.textContent = chat.type === "ai_personal" ? "Gemini AI" : chat.peer?.display_name || chat.title || "Чат";
    heading.append(title);
    if (chat.type === "ai_personal") {
      const badge = document.createElement("span");
      badge.className = "chat-ai-badge";
      badge.textContent = "AI";
      heading.append(badge);
    }
    const preview = document.createElement("span");
    preview.className = "chat-list-preview";
    const latestMessage = chat.latest_message;
    const mediaPreviews = {
      image: "📷 Фото",
      video: "🎥 Видео",
      voice: "🎤 Голосовое сообщение",
      sticker: "Стикер",
    };
    preview.textContent =
      latestMessage?.content ||
      mediaPreviews[latestMessage?.msg_type] ||
      (chat.type === "ai_personal" ? "Ваш личный ассистент" : `@${chat.peer?.username || ""}`);
    content.append(heading, preview);
    button.append(content);
    // Показываем статус для обычных чатов (peer) и для ИИ-чатов (всегда онлайн)
    if (chat.peer || chat.type === "ai_personal") {
      const status = document.createElement("span");
      status.className = `chat-online-dot${chat.online ? " is-online" : ""}`;
      status.title = chat.online_status || "не в сети";
      button.append(status);
    }
    listRoot.append(button);
  }
}

function renderMessage(message) {
  const mine = message.sender_id === currentUserId;
  const row = document.createElement("article");
  row.className = `chat-message-row${mine ? " is-mine" : ""}${message.sender_type === "ai" ? " is-ai" : ""}`;
  row.dataset.messageId = String(message.id);
  row.dataset.chatId = String(message.chat_id);

  const messageType = message.is_deleted_for_all ? "text" : message.msg_type || "text";
  if (messageType === "sticker" && message.media_url) {
    row.classList.add("is-sticker");
    const stickerWrap = document.createElement("div");
    stickerWrap.className = "chat-sticker-wrap";
    const sticker = document.createElement("img");
    sticker.className = "chat-sticker-image";
    sticker.src = message.media_url;
    sticker.alt = "Стикер";
    sticker.loading = "lazy";
    sticker.dataset.mediaStickerLightbox = "";
    sticker.dataset.chatId = String(message.chat_id);
    sticker.tabIndex = 0;
    sticker.setAttribute("role", "button");
    sticker.setAttribute("aria-label", "Открыть стикер");
    const time = document.createElement("time");
    time.className = "chat-sticker-time";
    time.textContent = message.pending ? "Отправка..." : formatTime(message.created_at);
    stickerWrap.append(sticker);
    row.append(stickerWrap, time);
    appendMessageActions(row, stickerWrap, message, mine, messageType);
    return row;
  }

  const bubble = document.createElement("div");
  bubble.className = "chat-message-bubble";
  if (message.reply_to) {
    const quote = document.createElement("div");
    quote.className = "chat-message-quote";
    const quoteSender = document.createElement("strong");
    quoteSender.textContent = message.reply_to.sender_type === "ai" ? "Gemini AI" : "Ответ на сообщение";
    const quoteText = document.createElement("span");
    quoteText.textContent = message.reply_to.content || "Сообщение удалено";
    quote.append(quoteSender, quoteText);
    bubble.append(quote);
  }
  if (messageType === "image" && message.media_url) {
    const image = document.createElement("img");
    image.className = "chat-media-image";
    image.src = message.media_url;
    image.alt = "Изображение";
    image.loading = "lazy";
    image.dataset.mediaLightbox = "";
    image.tabIndex = 0;
    image.setAttribute("role", "button");
    image.setAttribute("aria-label", "Открыть изображение");
    bubble.append(image);
  } else if (messageType === "video" && message.media_url) {
    const video = document.createElement("video");
    video.className = "chat-media-video";
    video.src = message.media_url;
    video.controls = true;
    video.preload = "metadata";
    bubble.append(video);
  } else if (messageType === "voice" && message.media_url) {
    const player = document.createElement("div");
    player.className = "media-voice-player";
    player.dataset.voicePlayer = "";

    const audio = document.createElement("audio");
    audio.src = message.media_url;
    audio.preload = "metadata";
    audio.dataset.voiceAudio = "";
    const durationSeconds = Number(message.media_meta?.duration_seconds);
    if (Number.isFinite(durationSeconds) && durationSeconds > 0) {
      audio.dataset.durationSeconds = String(durationSeconds);
    }

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "media-voice-toggle";
    toggle.dataset.voiceToggle = "";
    toggle.setAttribute("aria-label", "Воспроизвести голосовое сообщение");
    toggle.textContent = "▶";

    const details = document.createElement("div");
    details.className = "media-voice-details";
    const track = document.createElement("button");
    track.type = "button";
    track.className = "media-voice-track";
    track.dataset.voiceSeek = "";
    track.setAttribute("aria-label", "Перемотать голосовое сообщение");
    const progress = document.createElement("span");
    progress.dataset.voiceProgress = "";
    track.append(progress);

    const times = document.createElement("div");
    times.className = "media-voice-times";
    const currentTime = document.createElement("time");
    currentTime.dataset.voiceCurrent = "";
    currentTime.textContent = "0:00";
    const duration = document.createElement("time");
    duration.dataset.voiceDuration = "";
    const wholeDuration = Math.floor(durationSeconds);
    duration.textContent = Number.isFinite(durationSeconds) && durationSeconds > 0
      ? `${Math.floor(wholeDuration / 60)}:${String(wholeDuration % 60).padStart(2, "0")}`
      : "0:00";
    times.append(currentTime, duration);
    details.append(track, times);
    player.append(toggle, details, audio);
    bubble.append(player);
  } else {
    const text = document.createElement("p");
    text.className = "chat-message-content";
    text.textContent = message.content || "";
    bubble.append(text);
  }
  if (["image", "video", "voice"].includes(messageType) && message.content?.trim()) {
    const caption = document.createElement("p");
    caption.className = "chat-message-content chat-media-caption";
    caption.textContent = message.content;
    bubble.append(caption);
  }
  const metadata = document.createElement("div");
  metadata.className = "chat-message-meta";
  if (message.is_edited) {
    const edited = document.createElement("span");
    edited.textContent = "ред.";
    metadata.append(edited);
  }
  const time = document.createElement("time");
  time.textContent = message.pending ? "Отправка..." : formatTime(message.created_at);
  metadata.append(time);
  bubble.append(metadata);
  row.append(bubble);
  appendMessageActions(row, bubble, message, mine, messageType);
  return row;
}

function appendMessageActions(row, anchor, message, mine, messageType) {
  if (message.pending || message.is_deleted_for_all) return;
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "chat-message-menu-trigger";
  trigger.dataset.chatMenuTrigger = "";
  trigger.setAttribute("aria-label", "Действия с сообщением");
  trigger.setAttribute("aria-haspopup", "menu");
  trigger.setAttribute("aria-expanded", "false");
  trigger.textContent = "⋮";
  anchor.append(trigger);

  const menu = document.createElement("div");
  menu.className = "chat-message-actions";
  menu.hidden = true;
  menu.setAttribute("role", "menu");
  const definitions = [
    ["reply", "Ответить"],
    ...(mine && messageType === "text" ? [["edit", "Редактировать"]] : []),
    ["delete-me", "Удалить у себя"],
    ...(mine ? [["delete-all", "Удалить у всех"]] : []),
  ];
  for (const [action, label] of definitions) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.dataset.chatAction = action;
    button.dataset.messageId = String(message.id);
    button.setAttribute("role", "menuitem");
    if (action !== "reply") button.setAttribute("data-network-mutation", "");
    menu.append(button);
  }
  row.append(menu);
}

function renderMessages({ scrollToBottom = false } = {}) {
  const container = chatRoot?.querySelector("[data-chat-messages]");
  if (!container) return;
  closeMessageMenu(true);
  container.replaceChildren(...messages.map(renderMessage));
  if (scrollToBottom) container.scrollTop = container.scrollHeight;
}

function setHeader(chat) {
  const header = chatRoot.querySelector("[data-chat-header]");
  const empty = chatRoot.querySelector("[data-chat-empty]");
  const form = chatRoot.querySelector("[data-chat-form]");
  header.hidden = false;
  empty.hidden = true;
  form.hidden = false;
  const userBlock = header.querySelector("[data-chat-header-user]");
  userBlock.replaceChildren();
  userBlock.append(avatar(chat.peer, chat.type === "ai_personal"));
  const identity = document.createElement("div");
  identity.className = "chat-header-identity";
  const name = document.createElement("strong");
  name.textContent = chat.type === "ai_personal" ? "Gemini AI" : chat.peer?.display_name || chat.title || "Чат";
  const handle = document.createElement("span");
  handle.textContent = chat.type === "ai_personal" ? "Ваш личный ИИ-ассистент" : `@${chat.peer?.username || ""}`;
  identity.append(name, handle);
  userBlock.append(identity);
  const status = header.querySelector("[data-chat-status]");
  if (chat.type === "ai_personal") {
    status.textContent = "в сети";
    status.classList.add("is-online");
  } else {
    status.textContent = chat.online_status || "не в сети";
    status.classList.toggle("is-online", Boolean(chat.online));
  }
  header.querySelector("[data-chat-clear-ai]").hidden = chat.type !== "ai_personal";
  header.querySelector("[data-chat-clear-ai]").dataset.chatAction = "clear-ai";
  chatRoot.querySelector("[data-chat-load-older]").hidden = true;
}

async function loadChatList() {
  const token = getToken();
  if (!token) return [];
  const cachedChats = chatListCache.get(token);
  if (cachedChats) {
    chatItems = [...cachedChats];
    renderChatList();
  }
  const pendingRequest = chatListRequests.get(token);
  if (pendingRequest) return pendingRequest;
  const request = api("/api/chat/list")
    .then((result) => {
      const chats = result.chats || [];
      if (getToken() === token) {
        chatItems = chats;
        chatListCache.set(token, [...chats]);
        renderChatList();
      }
      return chats;
    })
    .finally(() => {
      if (chatListRequests.get(token) === request) {
        chatListRequests.delete(token);
      }
    });
  chatListRequests.set(token, request);
  return request;
}

function copyMessages(items) {
  return items.map((message) => ({ ...message }));
}

function rememberActiveChat() {
  if (!activeChat) return;
  chatHistoryCache.set(activeChat.id, {
    messages: copyMessages(messages),
    hasMore: activeHasMore,
  });
}

function rememberChatList() {
  const token = getToken();
  if (token) chatListCache.set(token, [...chatItems]);
}

function mergeIntoMessages(items, message) {
  const index = items.findIndex((item) => item.id === message.id);
  if (index >= 0) items[index] = message;
  else items.push(message);
  items.sort((left, right) => new Date(left.created_at) - new Date(right.created_at));
  return items;
}

function replaceOptimisticMessage(chatId, optimisticId, savedMessage) {
  const cached = chatHistoryCache.get(chatId);
  const isActive = activeChat?.id === chatId;
  if (!isActive && !cached) return;
  const target = isActive ? messages : cached.messages;
  const updated = target.filter((message) => message.id !== optimisticId);
  mergeIntoMessages(updated, savedMessage);
  chatHistoryCache.set(chatId, {
    messages: copyMessages(updated),
    hasMore: isActive ? activeHasMore : cached.hasMore,
  });
  if (isActive) {
    messages = updated;
    renderMessages({ scrollToBottom: true });
  }
}

function removeOptimisticMessage(chatId, optimisticId) {
  const cached = chatHistoryCache.get(chatId);
  const isActive = activeChat?.id === chatId;
  if (!isActive && !cached) return;
  const target = isActive ? messages : cached.messages;
  const updated = target.filter((message) => message.id !== optimisticId);
  chatHistoryCache.set(chatId, {
    messages: copyMessages(updated),
    hasMore: isActive ? activeHasMore : cached.hasMore,
  });
  if (isActive) {
    messages = updated;
    renderMessages({ scrollToBottom: true });
  }
}

function addMessageToCachedChat(message) {
  const cached = chatHistoryCache.get(message.chat_id);
  if (!cached) return;
  const updated = [...cached.messages];
  const pendingIndex = updated.findIndex(
    (item) =>
      item.pending &&
      item.content === message.content &&
      item.msg_type === message.msg_type &&
      item.media_url === message.media_url,
  );
  if (pendingIndex >= 0) updated.splice(pendingIndex, 1);
  mergeIntoMessages(updated, message);
  chatHistoryCache.set(message.chat_id, { ...cached, messages: updated });
}

function scheduleChatListRefresh() {
  if (chatListRefreshTimer) return;
  chatListRefreshTimer = window.setTimeout(() => {
    chatListRefreshTimer = null;
    loadChatList().catch(showError);
  }, 100);
}

function updateChatListFromMessage(message) {
  const chat = chatItems.find((item) => item.id === message.chat_id);
  if (!chat) {
    scheduleChatListRefresh();
    return;
  }
  if (message.is_deleted_for_all) {
    if (chat.latest_message?.id === message.id) scheduleChatListRefresh();
    return;
  }
  if (
    message.id !== chat.latest_message?.id &&
    Date.parse(message.created_at) < Date.parse(chat.updated_at)
  ) {
    return;
  }
  chat.latest_message = message;
  chat.updated_at = message.created_at || chat.updated_at;
  chatItems.sort((left, right) => {
    if (left.type === "ai_personal" || right.type === "ai_personal") {
      return left.type === right.type ? 0 : left.type === "ai_personal" ? -1 : 1;
    }
    return Date.parse(right.latest_message?.created_at || right.updated_at)
      - Date.parse(left.latest_message?.created_at || left.updated_at);
  });
  rememberChatList();
  renderChatList();
}
function closeMobileChat() {
  document.body.classList.remove("mobile-chat-open");
  activeChat = null;
  renderChatList();
}
async function openChat(chat) {
  const ownerToken = getToken();
  rememberActiveChat();
  const sequence = ++chatOpenSequence;
  // Очищаем индикатор печати при смене чата
  typingUsers.clear();
  const indicator = chatRoot?.querySelector("[data-chat-typing]");
  if (indicator) { indicator.hidden = true; indicator.innerHTML = ""; }
  if (typingIdleTimer) { window.clearTimeout(typingIdleTimer); typingIdleTimer = null; }
  activeChat = chat;
  document.body.classList.add("mobile-chat-open");
  replyTarget = null;
  editingMessageId = null;
  lastInputLength = 0;
  const emptyState = chatRoot.querySelector("[data-chat-empty]");
  if (emptyState) {
    emptyState.hidden = true;
    emptyState.style.display = "none";
  }
  setHeader(chat);
  updateReplyPreview();
  const cached = chatHistoryCache.get(chat.id);
  if (cached) {
    messages = copyMessages(cached.messages);
    activeHasMore = cached.hasMore;
    chatRoot.querySelector("[data-chat-load-older]").hidden = !activeHasMore;
    renderMessages({ scrollToBottom: true });
    refreshChatHistory(chat, sequence);
  } else {
    messages = [];
    activeHasMore = false;
    chatRoot.querySelector("[data-chat-messages]").replaceChildren();
    try {
      const page = await api(`/api/chat/${chat.id}/messages?limit=${PAGE_SIZE}`);
      if (getToken() !== ownerToken) return;
      const fetchedMessages = page.messages || [];
      if (sequence === chatOpenSequence && activeChat?.id === chat.id) {
        for (const localMessage of messages) {
          mergeIntoMessages(fetchedMessages, localMessage);
        }
      }
      chatHistoryCache.set(chat.id, {
        messages: copyMessages(fetchedMessages),
        hasMore: Boolean(page.has_more),
      });
      if (sequence !== chatOpenSequence || activeChat?.id !== chat.id) return;
      messages = fetchedMessages;
      activeHasMore = Boolean(page.has_more);
      chatRoot.querySelector("[data-chat-load-older]").hidden = !activeHasMore;
      renderMessages({ scrollToBottom: true });
    } catch (error) {
      if (sequence === chatOpenSequence && activeChat?.id === chat.id) throw error;
    }
  }
  renderChatList();
  chatRoot.querySelector("[data-chat-input]").focus();
}

async function refreshChatHistory(chat, sequence) {
  const ownerToken = getToken();
  try {
    const page = await api(`/api/chat/${chat.id}/messages?limit=${PAGE_SIZE}`);
    if (getToken() !== ownerToken) return;
    const fetchedMessages = page.messages || [];
    const cached = chatHistoryCache.get(chat.id);
    const previousMessages = activeChat?.id === chat.id
      ? messages
      : cached?.messages || [];
    const firstFetchedId = fetchedMessages.reduce(
      (minimum, message) => Number.isInteger(message.id)
        ? Math.min(minimum, message.id)
        : minimum,
      Number.POSITIVE_INFINITY,
    );
    const olderMessages = Number.isFinite(firstFetchedId)
      ? previousMessages.filter(
          (message) => Number.isInteger(message.id) && message.id < firstFetchedId,
        )
      : [];
    const transientMessages = previousMessages.filter(
      (message) => message.pending || message.streaming,
    );
    const refreshedMessages = [...olderMessages, ...fetchedMessages];
    for (const transient of transientMessages) {
      mergeIntoMessages(refreshedMessages, transient);
    }
    chatHistoryCache.set(chat.id, {
      messages: copyMessages(refreshedMessages),
      hasMore: Boolean(page.has_more),
    });
    if (sequence !== chatOpenSequence || activeChat?.id !== chat.id) return;
    const container = chatRoot.querySelector("[data-chat-messages]");
    const oldScrollTop = container.scrollTop;
    const wasAtBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight < 48;
    messages = refreshedMessages;
    activeHasMore = Boolean(page.has_more);
    chatRoot.querySelector("[data-chat-load-older]").hidden = !activeHasMore;
    renderMessages();
    const refreshedContainer = chatRoot.querySelector("[data-chat-messages]");
    refreshedContainer.scrollTop = wasAtBottom
      ? refreshedContainer.scrollHeight
      : oldScrollTop;
  } catch (error) {
    console.warn("Could not refresh cached chat history.", error);
  }
}

function upsertMessage(message) {
  mergeIntoMessages(messages, message);
  rememberActiveChat();
}

async function loadOlderMessages() {
  if (!activeChat || !messages.length) return;
  const chatId = activeChat.id;
  const ownerToken = getToken();
  const sequence = chatOpenSequence;
  const first = messages[0];
  if (!Number.isInteger(first.id)) return;
  const previousHeight = chatRoot.querySelector("[data-chat-messages]").scrollHeight;
  const page = await api(
    `/api/chat/${chatId}/messages?before_id=${first.id}&limit=${PAGE_SIZE}`,
  );
  if (getToken() !== ownerToken) return;
  const cached = chatHistoryCache.get(chatId);
  const current = activeChat?.id === chatId ? messages : cached?.messages || [];
  const combined = [...page.messages, ...current];
  const unique = [...new Map(combined.map((message) => [message.id, message])).values()];
  unique.sort((left, right) => new Date(left.created_at) - new Date(right.created_at));
  chatHistoryCache.set(chatId, {
    messages: copyMessages(unique),
    hasMore: Boolean(page.has_more),
  });
  if (sequence !== chatOpenSequence || activeChat?.id !== chatId) return;
  messages = unique;
  activeHasMore = Boolean(page.has_more);
  chatRoot.querySelector("[data-chat-load-older]").hidden = !activeHasMore;
  renderMessages();
  const container = chatRoot.querySelector("[data-chat-messages]");
  container.scrollTop = container.scrollHeight - previousHeight;
}

function setReplyTarget(messageId) {
  replyTarget = messages.find((message) => message.id === messageId) || null;
  editingMessageId = null;
  updateReplyPreview();
  chatRoot.querySelector("[data-chat-input]").focus();
}

function updateReplyPreview() {
  const preview = chatRoot?.querySelector("[data-chat-reply]");
  if (!preview) return;
  preview.replaceChildren();
  const target = editingMessageId
    ? messages.find((message) => message.id === editingMessageId)
    : replyTarget;
  preview.hidden = !target;
  if (!target) return;
  const label = document.createElement("span");
  label.textContent = editingMessageId ? "Редактирование сообщения" : "Ответ на сообщение";
  const content = document.createElement("strong");
  content.textContent = target.content || "Сообщение удалено";
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "×";
  close.setAttribute("aria-label", "Отменить");
  close.dataset.chatAction = "dismiss-reply";
  preview.append(label, content, close);
}

async function sendCurrentMessage() {
  if (!activeChat) return;
  const input = chatRoot.querySelector("[data-chat-input]");
  const content = input.value.trim();
  if (!content) return;
  if (editingMessageId) {
    const messageId = editingMessageId;
    const chatId = activeChat.id;
    const ownerToken = getToken();
    await api(`/api/chat/messages/${messageId}`, {
      method: "PATCH",
      body: { content },
    });
    if (getToken() !== ownerToken || activeChat?.id !== chatId) return;
    const message = messages.find((item) => item.id === messageId);
    if (message) {
      message.content = content;
      message.is_edited = true;
    }
    editingMessageId = null;
    updateReplyPreview();
    input.value = "";
    input.style.height = "auto";
    renderMessages({ scrollToBottom: true });
    return;
  }
  const optimisticId = `pending-${crypto.randomUUID()}`;
  const optimistic = {
    id: optimisticId,
    chat_id: activeChat.id,
    sender_id: currentUserId,
    sender_type: "user",
    content,
    msg_type: "text",
    media_url: null,
    media_meta: null,
    reply_to_id: replyTarget?.id || null,
    reply_to: replyTarget
      ? {
          id: replyTarget.id,
          sender_id: replyTarget.sender_id,
          sender_type: replyTarget.sender_type,
          content: replyTarget.content,
          is_deleted_for_all: replyTarget.is_deleted_for_all,
        }
      : null,
    is_edited: false,
    is_deleted_for_all: false,
    created_at: new Date().toISOString(),
    pending: true,
  };
  const chatId = activeChat.id;
  const ownerToken = getToken();
  messages.push(optimistic);
  rememberActiveChat();
  renderMessages({ scrollToBottom: true });
  input.value = "";
  input.style.height = "auto";
  lastInputLength = 0;
  stopTyping(); // Останавливаем индикатор печати при отправке
  replyTarget = null;
  updateReplyPreview();
  try {
    const saved = await api(`/api/chat/${chatId}/messages`, {
      method: "POST",
      body: { content, reply_to_id: optimistic.reply_to_id },
    });
    if (getToken() !== ownerToken) return;
    replaceOptimisticMessage(chatId, optimisticId, saved);
    updateChatListFromMessage(saved);
  } catch (error) {
    if (getToken() !== ownerToken) return;
    removeOptimisticMessage(chatId, optimisticId);
    if (activeChat?.id === chatId) input.value = content;
    showError(error);
  }
}

async function sendMediaMessage(
  messageType,
  mediaUrl,
  content = "",
  targetChatId = activeChat?.id,
  mediaMeta = null,
) {
  if (!targetChatId) throw new Error("Сначала выберите беседу.");
  const ownerToken = getToken();
  const optimisticId = `pending-${crypto.randomUUID()}`;
  const optimistic = {
    id: optimisticId,
    chat_id: targetChatId,
    sender_id: currentUserId,
    sender_type: "user",
    content,
    msg_type: messageType,
    media_url: mediaUrl,
    media_meta: mediaMeta,
    reply_to_id: replyTarget?.id || null,
    reply_to: null,
    is_edited: false,
    is_deleted_for_all: false,
    created_at: new Date().toISOString(),
    pending: true,
  };
  const isCurrentChat = () => activeChat?.id === targetChatId;
  if (isCurrentChat()) {
    messages.push(optimistic);
    rememberActiveChat();
    renderMessages({ scrollToBottom: true });
    replyTarget = null;
    updateReplyPreview();
  } else if (chatHistoryCache.has(targetChatId)) {
    addMessageToCachedChat(optimistic);
  }
  try {
    const saved = await api(`/api/chat/${targetChatId}/messages`, {
      method: "POST",
      body: {
        content,
        message_type: messageType,
        media_url: mediaUrl,
        media_meta: mediaMeta,
        reply_to_id: optimistic.reply_to_id,
      },
    });
    if (getToken() !== ownerToken) return null;
    replaceOptimisticMessage(targetChatId, optimisticId, saved);
    updateChatListFromMessage(saved);
    return saved;
  } catch (error) {
    if (getToken() !== ownerToken) return null;
    removeOptimisticMessage(targetChatId, optimisticId);
    throw error;
  }
}

async function editMessage(messageId) {
  const message = messages.find((item) => item.id === messageId);
  if (!message || message.sender_id !== currentUserId || message.msg_type !== "text") return;
  editingMessageId = messageId;
  replyTarget = null;
  const input = chatRoot.querySelector("[data-chat-input]");
  input.value = message.content || "";
  input.focus();
  updateReplyPreview();
}

async function deleteMessage(messageId, scope) {
  await api(`/api/chat/messages/${messageId}?scope=${scope}`, { method: "DELETE" });
  if (scope === "me") {
    messages = messages.filter((message) => message.id !== messageId);
  } else {
    const message = messages.find((item) => item.id === messageId);
    if (message) {
      message.content = "Это сообщение удалено.";
      message.is_deleted_for_all = true;
    }
  }
  rememberActiveChat();
  renderMessages();
  await loadChatList();
}

async function clearAiHistory() {
  if (!activeChat || activeChat.type !== "ai_personal") return;
  await api("/api/ai/clear-history", { method: "POST" });
  messages = [];
  rememberActiveChat();
  renderMessages();
  window.PulseCore.showToast({ message: "История ИИ-чата очищена.", type: "success" });
}

function sendTyping() {
  if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
  if (activeChat.type === "ai_personal") return; // ИИ не нужно знать, что мы печатаем
  socket.send({ type: "chat.typing", chat_id: activeChat.id });
  if (typingTimer) window.clearTimeout(typingTimer);
  typingTimer = window.setTimeout(() => {
    typingTimer = null;
  }, 1200);
}

function stopTyping() {
  if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
  if (activeChat.type === "ai_personal") return;
  socket.send({ type: "chat.typing.stop", chat_id: activeChat.id });
  if (typingTimer) {
    window.clearTimeout(typingTimer);
    typingTimer = null;
  }
}

function formatTypingText(users) {
  const names = Array.from(users.values()).map(u => u.name);
  if (names.length === 1) return `${names[0]} печатает...`;
  if (names.length === 2) return `${names[0]} и ${names[1]} печатают...`;
  return `${names[0]}, ${names[1]} и ещё ${names.length - 2} печатают...`;
}

function updateTypingIndicator() {
  const indicator = chatRoot?.querySelector("[data-chat-typing]");
  if (!indicator) return;
  if (typingUsers.size === 0) {
    indicator.hidden = true;
    indicator.innerHTML = "";
    return;
  }
  indicator.hidden = false;
  const text = formatTypingText(typingUsers);
  indicator.innerHTML = `<span>${text}</span><span class="chat-typing-dots"><span></span><span></span><span></span></span>`;
}

function handleTypingStart(userId) {
  if (!activeChat) return;
  // Не показываем индикатор для себя
  if (userId === currentUserId) return;
  // Для ИИ-чатов не показываем (ИИ не печатает, он генерирует)
  if (activeChat.type === "ai_personal") return;
  // Получаем имя пользователя
  let name = "Собеседник";
  if (activeChat.peer && activeChat.peer.id === userId) {
    name = activeChat.peer.display_name;
  } else if (activeChat.type === "group") {
    // TODO: для групп получить имя из списка участников
    name = `Участник ${userId}`;
  }
  typingUsers.set(userId, { name, timeout: null });
  // Авто-очистка через 3 сек если не придет stop
  const timeout = window.setTimeout(() => {
    typingUsers.delete(userId);
    updateTypingIndicator();
  }, 3500);
  typingUsers.get(userId).timeout = timeout;
  updateTypingIndicator();
}

function handleTypingStop(userId) {
  const entry = typingUsers.get(userId);
  if (entry?.timeout) window.clearTimeout(entry.timeout);
  typingUsers.delete(userId);
  updateTypingIndicator();
}

function handleSocketMessage(event) {
  let payload;
  try {
    payload = JSON.parse(event.data);
  } catch {
    return;
  }
  if (payload.type === "chat.message.new" && payload.message) {
    const message = payload.message;
    addMessageToCachedChat(message);
    if (activeChat?.id === message.chat_id) {
      const pending = messages.findIndex(
        (item) =>
          item.pending &&
          item.chat_id === message.chat_id &&
          item.content === message.content &&
          item.msg_type === message.msg_type &&
          item.media_url === message.media_url,
      );
      if (pending >= 0) messages.splice(pending, 1);
      upsertMessage(message);
      renderMessages({ scrollToBottom: true });
    }
    updateChatListFromMessage(message);
  } else if (payload.type === "chat.message.edited" && payload.message) {
    updateChatListFromMessage(payload.message);
    addMessageToCachedChat(payload.message);
    if (activeChat?.id === payload.message.chat_id) {
      upsertMessage(payload.message);
      renderMessages();
    }
  } else if (
    payload.type === "chat.message.deleted" &&
    ["all", "me"].includes(payload.scope)
  ) {
    const listedChat = chatItems.find((item) => item.id === payload.chat_id);
    if (listedChat?.latest_message?.id === payload.message_id) {
      scheduleChatListRefresh();
    }
    if (activeChat?.id === payload.chat_id) {
      if (payload.scope === "me") {
        messages = messages.filter((message) => message.id !== payload.message_id);
      } else {
        const message = messages.find((item) => item.id === payload.message_id);
        if (message) {
          message.content = payload.content;
          message.is_deleted_for_all = true;
        }
      }
      rememberActiveChat();
      renderMessages();
    }
    const cached = chatHistoryCache.get(payload.chat_id);
    if (cached) {
      const deleted = payload.scope === "me"
        ? cached.messages.filter((message) => message.id !== payload.message_id)
        : cached.messages.map((message) =>
            message.id === payload.message_id
              ? { ...message, content: payload.content, is_deleted_for_all: true }
              : message,
          );
      chatHistoryCache.set(payload.chat_id, { ...cached, messages: deleted });
    }
  } else if (payload.type === "chat.typing" && activeChat?.id === payload.chat_id) {
    handleTypingStart(payload.user_id);
  } else if (payload.type === "chat.typing.stop" && activeChat?.id === payload.chat_id) {
    handleTypingStop(payload.user_id);
  } else if (payload.type === "ai.stream.start" && activeChat?.id === payload.chat_id) {
    const placeholder = {
      id: `stream-${payload.stream_id}`,
      stream_id: payload.stream_id,
      chat_id: payload.chat_id,
      sender_id: null,
      sender_type: "ai",
      content: "",
      msg_type: "text",
      created_at: new Date().toISOString(),
      streaming: true,
      is_edited: false,
    };
    messages.push(placeholder);
    renderMessages({ scrollToBottom: true });
  } else if (payload.type === "ai.stream.chunk" && activeChat?.id === payload.chat_id) {
    const target = messages.find((message) => message.stream_id === payload.stream_id);
    if (target) {
      target.content += payload.delta || "";
      renderMessages({ scrollToBottom: true });
    }
  } else if (payload.type === "ai.stream.end" && payload.message) {
    messages = messages.filter((message) => message.stream_id !== payload.stream_id);
    const cached = chatHistoryCache.get(payload.chat_id);
    if (cached) {
      chatHistoryCache.set(payload.chat_id, {
        ...cached,
        messages: cached.messages.filter(
          (message) => message.stream_id !== payload.stream_id,
        ),
      });
    }
    addMessageToCachedChat(payload.message);
    if (activeChat?.id === payload.chat_id) {
      upsertMessage(payload.message);
      renderMessages({ scrollToBottom: true });
    }
    updateChatListFromMessage(payload.message);
  } else if (payload.type === "ai.history.cleared") {
    chatHistoryCache.delete(payload.chat_id);
    if (activeChat?.id === payload.chat_id) {
      messages = [];
      activeHasMore = false;
      renderMessages();
    }
  } else if (payload.type === "chat.error") {
    window.PulseCore.showToast({ message: payload.detail || "Ошибка чата.", type: "error" });
  }
}
/** функция синхронизации WebSocket-соединения **/
function syncSocket() {
  const token = getToken();
  if (token === socketToken) return;
  socket?.close();
  socket = null;
  chatHistoryCache.clear();
  chatListCache.clear();
  chatListRequests.clear();
  chatItems = [];
  activeChat = null;
  document.body.classList.remove("mobile-chat-open");
  messages = [];
  replyTarget = null;
  editingMessageId = null;
  typingUsers.clear();
  if (typingIdleTimer) { window.clearTimeout(typingIdleTimer); typingIdleTimer = null; }
  activeHasMore = false;
  chatOpenSequence += 1;
  if (chatRoot) {
    chatRoot.querySelector("[data-chat-messages]")?.replaceChildren();
    chatRoot.querySelector("[data-chat-header]").hidden = true;
    chatRoot.querySelector("[data-chat-form]").hidden = true;
    chatRoot.querySelector("[data-chat-empty]").hidden = false;
    chatRoot.querySelector("[data-chat-empty]").style.display = "";
    chatRoot.querySelector("[data-chat-load-older]").hidden = true;
    chatRoot.querySelector("[data-chat-input]").value = "";
    updateReplyPreview();
  }
  socketToken = token;
  if (!token) {
    currentUserId = null;
    renderChatList();
    return;
  }
  socket = window.PulseCore.connectWebSocket(`/api/chat/ws?token=${encodeURIComponent(token)}`, {
    onMessage: handleSocketMessage,
    onError: () => console.warn("Chat WebSocket connection failed."),
  });
  bootstrap().catch(showError);
}


async function bootstrap() {
  const token = getToken();
  if (!token) return;
  const [user, result] = await Promise.all([
    waitForAuthUser(token),
    loadChatList(),
  ]);
  if (!user || getToken() !== token) return;
  currentUserId = user.id;
  chatItems = result;
  rememberChatList();
  if (activeChat) {
    const refreshed = chatItems.find((chat) => chat.id === activeChat.id);
    if (!refreshed) {
      activeChat = null;
      messages = [];
      chatRoot.querySelector("[data-chat-header]").hidden = true;
      chatRoot.querySelector("[data-chat-form]").hidden = true;
      chatRoot.querySelector("[data-chat-empty]").hidden = false;
      chatRoot.querySelector("[data-chat-messages]").replaceChildren();
    } else {
      activeChat = refreshed;
    }
  }
}

function waitForAuthUser(token) {
  const getState = () => window.PulseAuth?.getState?.();
  const currentState = getState();
  if (currentState?.ready) {
    return Promise.resolve(currentState.token === token ? currentState.user : null);
  }
  return new Promise((resolve) => {
    let timeout = null;
    const finish = () => {
      document.removeEventListener("pulsechat:auth-state", finish);
      if (timeout) window.clearTimeout(timeout);
      const state = getState();
      resolve(state?.ready && state.token === token ? state.user : null);
    };
    document.addEventListener("pulsechat:auth-state", finish);
    timeout = window.setTimeout(finish, 5000);
    const latestState = getState();
    if (latestState?.ready) finish();
  });
}

function initialize() {
  if (!window.PulseCore || !document.querySelector('[data-slot="main-workspace"]')) return;
  registerViews();
  document.addEventListener("storage", syncSocket);
  tokenPoll = window.setInterval(syncSocket, 1500);
  syncSocket();
  window.PulseChat = {
    getActiveChatId() {
      return activeChat?.id ?? null;
    },
    sendMediaMessage,
    async openDirectChat(userId) {
      const result = await api(`/api/chat/direct/${Number(userId)}`, { method: "POST" });
      await loadChatList();
      await openChat(result.chat);
    },
    openAiChat() {
      const aiChat = chatItems.find((chat) => chat.type === "ai_personal");
      if (aiChat) return openChat(aiChat);
      return loadChatList().then(() => {
        const chat = chatItems.find((item) => item.type === "ai_personal");
        if (chat) return openChat(chat);
        throw new Error("Персональный ИИ-чат пока недоступен.");
      });
    },
  };
  window.addEventListener("beforeunload", () => {
    window.clearInterval(tokenPoll);
    window.clearTimeout(chatListRefreshTimer);
    window.clearTimeout(typingTimer);
    window.clearTimeout(typingIdleTimer);
    socket?.close();
  }, { once: true });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initialize, { once: true });
} else {
  initialize();
}
