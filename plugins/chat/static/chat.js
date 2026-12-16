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
let activeChatFetchController = null;
let activeChatModalKey = null;
let socket = null;

let socketToken = null;
let typingTimer = null;
let typingIdleTimer = null;
let voiceRecordingKeepalive = null;
let lastActivitySignature = "";
const typingUsers = new Map(); // user_id -> { id, display_name, avatar_url, timeout }
const recordingUsers = new Map(); // user_id -> { id, display_name, avatar_url, timeout }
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

function showError(error) {
  window.PulseCore.showToast({
    message: error instanceof Error ? error.message : "Не удалось выполнить операцию.",
    type: "error",
  });
}

function showSuccess(message) {
  window.PulseCore.showToast({ message, type: "success" });
}

function avatar(user, variant = "user") {
  const element = document.createElement("span");
  const isAi = variant === true || variant === "ai";
  const isGroup = variant === "group";
  element.className = `chat-avatar${isAi ? " is-ai" : ""}${isGroup ? " is-group" : ""}`;
  if (user?.id) element.dataset.userId = String(user.id);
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
      element.textContent = (user.display_name || user.username || user.title || "?").slice(0, 1).toUpperCase();
    }, { once: true });
    element.append(image);
  } else {
    element.textContent = (user?.display_name || user?.username || user?.title || (isGroup ? "Г" : "?"))
      .slice(0, 1)
      .toUpperCase();
  }
  return element;
}

function pluralMembers(count) {
  const n = Math.abs(Number(count) || 1);
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return `${n} участник`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${n} участника`;
  return `${n} участников`;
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
      <div class="chat-inactive-banner" data-chat-inactive-banner hidden>Вы больше не являетесь участником этой группы</div>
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
  document.querySelector("[data-create-group-btn]")?.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    openCreateGroupModal().catch(showError);
  });

  listRoot?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-chat-id]");
    if (!item) return;
    const chat = chatItems.find((candidate) => candidate.id === Number(item.dataset.chatId));
    if (chat) openChat(chat).catch(showError);
  });

  chatRoot?.addEventListener("click", (event) => {
    const headerUser = event.target.closest("[data-chat-header-user]");
    if (headerUser && activeChat) {
      if (activeChat.type === "group") {
        window.PulseProfile?.openGroup(activeChat.id);
        return;
      }
      if (activeChat.type === "direct" && activeChat.peer?.id) {
        window.PulseProfile?.openUser(activeChat.peer.id, { chatId: activeChat.id });
        return;
      }
    }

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
    if (button) {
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
      return;
    }

    // Мобильное выделение сообщения по тапу, чтобы показать кнопку ⋮
    const tappedRow = event.target.closest(".chat-message-row:not(.is-system)");
    const previousSelected = chatRoot.querySelector(".chat-message-row.is-touch-selected");
    if (previousSelected && previousSelected !== tappedRow) {
      previousSelected.classList.remove("is-touch-selected");
    }
    if (tappedRow && !event.target.closest("button, a, video, audio, [data-media-lightbox], [data-media-sticker-lightbox]")) {
      tappedRow.classList.toggle("is-touch-selected");
    }
  });

  chatRoot?.addEventListener("contextmenu", (event) => {
    const row = event.target.closest(".chat-message-row:not(.is-system)");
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
    if (event.key === "Escape") {
      closeMessageMenu();
      activeChatModalKey = null;
      document.querySelector("[data-chat-modal]")?.remove();
    }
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
    if (len > 0) {
      if (!typingTimer) {
        sendTyping();
      }
      if (typingIdleTimer) window.clearTimeout(typingIdleTimer);
      typingIdleTimer = window.setTimeout(() => {
        typingIdleTimer = null;
        stopTyping();
      }, 3000);
    } else if (lastInputLength > 0) {
      if (typingIdleTimer) {
        window.clearTimeout(typingIdleTimer);
        typingIdleTimer = null;
      }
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
    empty.textContent = "Найдите друзей или создайте группу (+), чтобы начать общение";
    listRoot.append(empty);
    return;
  }
  for (const chat of chatItems) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `chat-list-item${activeChat?.id === chat.id ? " is-active" : ""}`;
    button.dataset.chatId = String(chat.id);
    if (chat.peer?.id) button.dataset.userId = String(chat.peer.id);

    if (chat.type === "ai_personal") {
      button.append(avatar(null, "ai"));
    } else if (chat.type === "group") {
      button.append(avatar({ title: chat.title, avatar_url: chat.avatar_url }, "group"));
    } else {
      button.append(avatar(chat.peer, "user"));
    }

    const content = document.createElement("span");
    content.className = "chat-list-copy";
    const heading = document.createElement("span");
    heading.className = "chat-list-heading";
    const title = document.createElement("strong");
    if (chat.peer?.id) title.dataset.userNameId = String(chat.peer.id);
    title.textContent =
      chat.type === "ai_personal"
        ? "Gemini AI"
        : chat.type === "group"
          ? chat.title || "Группа"
          : chat.peer?.display_name || chat.title || "Чат";
    heading.append(title);

    if (chat.type === "ai_personal") {
      const badge = document.createElement("span");
      badge.className = "chat-ai-badge";
      badge.textContent = "AI";
      heading.append(badge);
    } else if (chat.type === "group") {
      const badge = document.createElement("span");
      badge.className = "chat-group-badge";
      badge.textContent = `ГРУППА · ${chat.member_count || 1}`;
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
    const latestBody =
      latestMessage?.content || mediaPreviews[latestMessage?.msg_type] || "";
    const senderPrefix =
      chat.type === "group" &&
      latestMessage &&
      latestMessage.sender_type === "user" &&
      latestMessage.sender?.display_name
        ? `${latestMessage.sender_id === currentUserId ? "Вы" : latestMessage.sender.display_name}: `
        : "";
    preview.textContent =
      latestBody
        ? `${senderPrefix}${latestBody}`
        : chat.type === "ai_personal"
          ? "Ваш личный ассистент"
          : chat.type === "group"
            ? pluralMembers(chat.member_count || 1)
            : `@${chat.peer?.username || ""}`;
    content.append(heading, preview);
    button.append(content);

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
  if (message.sender_type === "system") {
    const sysRow = document.createElement("article");
    sysRow.className = "chat-message-row is-system";
    sysRow.dataset.messageId = String(message.id);
    const pill = document.createElement("div");
    pill.className = "chat-system-pill";
    pill.textContent = message.content || "";
    sysRow.append(pill);
    return sysRow;
  }

  const mine = message.sender_id === currentUserId;
  const row = document.createElement("article");
  row.className = `chat-message-row${mine ? " is-mine" : ""}${message.sender_type === "ai" ? " is-ai" : ""}`;
  row.dataset.messageId = String(message.id);
  row.dataset.chatId = String(message.chat_id);

  const showGroupSender =
    activeChat?.type === "group" && !mine && message.sender_type === "user";
  if (showGroupSender && message.sender_id) {
    const senderAv = avatar(
      message.sender || { id: message.sender_id, display_name: `Участник #${message.sender_id}` },
      "user",
    );
    senderAv.classList.add("chat-group-msg-avatar");
    senderAv.title = "Нажмите для просмотра фото";
    senderAv.addEventListener("click", (e) => {
      e.stopPropagation();
      const targetUserId = message.sender_id;
      const avatarUrl = message.sender?.avatar_url;
      if (avatarUrl && window.PulseMedia?.openLightbox) {
        window.PulseMedia.openLightbox(avatarUrl, {
          actionLabel: "Подробнее",
          onAction: () => window.PulseProfile?.openUser(targetUserId, { chatId: message.chat_id }),
        });
      } else {
        window.PulseProfile?.openUser(targetUserId, { chatId: message.chat_id });
      }
    });
    row.append(senderAv);
  }
  const messageType = message.is_deleted_for_all ? "text" : message.msg_type || "text";
  if (message.msg_type === "sticker") {
    const stickerWrap = document.createElement("div");
    stickerWrap.className = "chat-sticker-wrap";
    if (showGroupSender) {
      const senderLabel = document.createElement("span");
      senderLabel.className = "chat-message-sender";
      senderLabel.textContent = message.sender?.display_name || `Участник #${message.sender_id}`;
      senderLabel.style.cursor = "pointer";
      senderLabel.addEventListener("click", (e) => {
        e.stopPropagation();
        if (message.sender_id) {
          window.PulseProfile?.openUser(message.sender_id, { chatId: message.chat_id });
        }
      });
      stickerWrap.append(senderLabel);
    }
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
  if (showGroupSender) {
    const senderLabel = document.createElement("span");
    senderLabel.className = "chat-message-sender";
    senderLabel.textContent = message.sender?.display_name || `Участник #${message.sender_id}`;
    senderLabel.style.cursor = "pointer";
    senderLabel.addEventListener("click", (e) => {
      e.stopPropagation();
      if (message.sender_id) {
        window.PulseProfile?.openUser(message.sender_id, { chatId: message.chat_id });
      }
    });
    bubble.append(senderLabel);
  }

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
  if (message.pending || message.is_deleted_for_all || message.sender_type === "system") return;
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

function syncChatMembershipUI(chat) {
  const form = chatRoot?.querySelector("[data-chat-form]");
  const banner = chatRoot?.querySelector("[data-chat-inactive-banner]");
  const isInactiveGroup = Boolean(chat && chat.type === "group" && chat.is_member === false);
  if (form) form.hidden = isInactiveGroup;
  if (banner) banner.hidden = !isInactiveGroup;
  if (isInactiveGroup) {
    setReplyTarget(null);
  }
}

function setHeader(chat) {
  const header = chatRoot.querySelector("[data-chat-header]");
  const empty = chatRoot.querySelector("[data-chat-empty]");
  header.hidden = false;
  empty.hidden = true;
  syncChatMembershipUI(chat);
  const canOpenProfile = chat.type === "group" || (chat.type === "direct" && Boolean(chat.peer?.id));
  const userBlock = header.querySelector("[data-chat-header-user]");
  userBlock.replaceChildren();
  userBlock.classList.toggle("is-clickable", canOpenProfile);
  userBlock.title =
    chat.type === "group"
      ? "Открыть данные группы"
      : chat.type === "direct"
        ? "Открыть профиль пользователя"
        : "";

  if (chat.type === "ai_personal") {
    userBlock.append(avatar(null, "ai"));
  } else if (chat.type === "group") {
    userBlock.append(avatar({ title: chat.title, avatar_url: chat.avatar_url }, "group"));
  } else {
    userBlock.append(avatar(chat.peer, "user"));
  }

  const identity = document.createElement("div");
  identity.className = "chat-header-identity";
  const name = document.createElement("strong");
  if (chat.peer?.id) name.dataset.userNameId = String(chat.peer.id);
  name.textContent =
    chat.type === "ai_personal"
      ? "Gemini AI"
      : chat.type === "group"
        ? chat.title || "Группа"
        : chat.peer?.display_name || chat.title || "Чат";
  const handle = document.createElement("span");
  if (chat.peer?.id) handle.dataset.userHandleId = String(chat.peer.id);
  handle.textContent =
    chat.type === "ai_personal"
      ? "Ваш личный ИИ-ассистент"
      : chat.type === "group"
        ? chat.is_member !== false
          ? `${pluralMembers(chat.member_count || 1)} · нажмите для управления`
          : `${pluralMembers(chat.member_count || 0)} · архив`
        : `@${chat.peer?.username || ""}`;
  identity.append(name, handle);
  userBlock.append(identity);

  const status = header.querySelector("[data-chat-status]");
  if (chat.type === "ai_personal") {
    status.textContent = "в сети";
    status.classList.add("is-online");
  } else if (chat.type === "group") {
    status.textContent = pluralMembers(chat.member_count || 1);
    status.classList.remove("is-online");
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
        if (activeChat) {
          const updatedActive = chats.find((c) => c.id === activeChat.id);
          if (updatedActive) {
            activeChat = updatedActive;
            setHeader(updatedActive);
          }
        }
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

function isLocalPendingMessage(message) {
  return Boolean(message?.pending || message?.streaming || !Number.isFinite(Number(message?.id)));
}

function mergeIntoMessages(items, message) {
  const index = items.findIndex((item) => item.id === message.id);
  if (index >= 0) items[index] = message;
  else items.push(message);
  items.sort((left, right) => {
    const leftPending = isLocalPendingMessage(left);
    const rightPending = isLocalPendingMessage(right);
    if (leftPending !== rightPending) return leftPending ? 1 : -1;
    if (leftPending && rightPending) {
      return new Date(left.created_at) - new Date(right.created_at);
    }
    return Number(left.id) - Number(right.id);
  });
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

function clearActivityIndicators() {
  for (const entry of typingUsers.values()) {
    if (entry.timeout) window.clearTimeout(entry.timeout);
  }
  for (const entry of recordingUsers.values()) {
    if (entry.timeout) window.clearTimeout(entry.timeout);
  }
  if (voiceRecordingKeepalive) {
    window.clearInterval(voiceRecordingKeepalive);
    voiceRecordingKeepalive = null;
  }
  typingUsers.clear();
  recordingUsers.clear();
  lastActivitySignature = "";
  updateTypingIndicator();
}

async function openChat(chat) {
  const ownerToken = getToken();
  rememberActiveChat();
  activeChatFetchController?.abort();
  const controller = new AbortController();
  activeChatFetchController = controller;
  const sequence = ++chatOpenSequence;
  clearActivityIndicators();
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
      const page = await api(`/api/chat/${chat.id}/messages?limit=${PAGE_SIZE}`, {
        signal: controller.signal,
      });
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
      if (error?.name === "AbortError") return;
      if (sequence === chatOpenSequence && activeChat?.id === chat.id) throw error;
    }
  }
  renderChatList();
  if (chat.is_member !== false) {
    chatRoot.querySelector("[data-chat-input]").focus();
  }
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
  stopTyping();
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
  showSuccess("История ИИ-чата очищена.");
}

function sendTyping() {
  if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
  if (activeChat.type === "ai_personal" || activeChat.is_member === false) return;
  socket.send({ type: "chat.typing", chat_id: activeChat.id });
  if (typingTimer) window.clearTimeout(typingTimer);
  typingTimer = window.setTimeout(() => {
    typingTimer = null;
  }, 1800);
}

function stopTyping() {
  if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
  if (activeChat.type === "ai_personal") return;
  socket.send({ type: "chat.typing.stop", chat_id: activeChat.id });
  if (typingTimer) {
    window.clearTimeout(typingTimer);
    typingTimer = null;
  }
  if (typingIdleTimer) {
    window.clearTimeout(typingIdleTimer);
    typingIdleTimer = null;
  }
}

function createActivityAvatar(entry) {
  const span = document.createElement("span");
  span.className = "chat-activity-avatar";
  span.title = entry.display_name || "Участник";
  if (entry.avatar_url) {
    const img = document.createElement("img");
    img.src = entry.avatar_url;
    img.alt = "";
    img.addEventListener("error", () => {
      img.remove();
      span.textContent = (entry.display_name || "?").slice(0, 1).toUpperCase();
    }, { once: true });
    span.append(img);
  } else {
    span.textContent = (entry.display_name || "?").slice(0, 1).toUpperCase();
  }
  return span;
}

function formatActivityText(entries, { singleVerb, pluralVerb }) {
  const list = Array.from(entries.values());
  if (!list.length) return "";
  return list.length === 1
    ? `${list[0].display_name} ${singleVerb}`
    : pluralVerb;
}

function buildActivityBlock(entries, { singleVerb, pluralVerb, isVoice = false }) {
  const list = Array.from(entries.values());
  const wrap = document.createElement("span");
  wrap.className = "chat-activity-group";

  const stack = document.createElement("span");
  stack.className = "chat-activity-avatars";
  for (const item of list.slice(0, 4)) {
    stack.append(createActivityAvatar(item));
  }
  wrap.append(stack);

  const label = document.createElement("span");
  label.textContent = formatActivityText(entries, { singleVerb, pluralVerb });
  wrap.append(label);

  if (isVoice) {
    const wave = document.createElement("span");
    wave.className = "chat-voice-wave";
    wave.innerHTML = "<span></span><span></span><span></span>";
    wrap.append(wave);
  } else {
    const dots = document.createElement("span");
    dots.className = "chat-typing-dots";
    dots.innerHTML = "<span></span><span></span><span></span>";
    wrap.append(dots);
  }
  return wrap;
}

function updateTypingIndicator() {
  const indicator = chatRoot?.querySelector("[data-chat-typing]");
  if (!indicator) return;
  const typingText = formatActivityText(typingUsers, {
    singleVerb: "печатает...",
    pluralVerb: "печатают...",
  });
  const recordingText = formatActivityText(recordingUsers, {
    singleVerb: "записывает ГС...",
    pluralVerb: "записывают ГС...",
  });
  const signature = `${typingText}|${recordingText}`;
  if (signature === lastActivitySignature) return;
  lastActivitySignature = signature;

  indicator.replaceChildren();
  if (!typingText && !recordingText) {
    indicator.hidden = true;
    return;
  }
  indicator.hidden = false;
  if (typingUsers.size > 0) {
    indicator.append(
      buildActivityBlock(typingUsers, {
        singleVerb: "печатает...",
        pluralVerb: "печатают...",
        isVoice: false,
      }),
    );
  }
  if (recordingUsers.size > 0) {
    indicator.append(
      buildActivityBlock(recordingUsers, {
        singleVerb: "записывает ГС...",
        pluralVerb: "записывают ГС...",
        isVoice: true,
      }),
    );
  }
}

function resolveActivityUser(userId, userObj) {
  if (userObj?.display_name) {
    return {
      id: userId,
      display_name: userObj.display_name,
      avatar_url: userObj.avatar_url || null,
    };
  }
  if (activeChat?.peer && activeChat.peer.id === userId) {
    return {
      id: userId,
      display_name: activeChat.peer.display_name,
      avatar_url: activeChat.peer.avatar_url || null,
    };
  }
  return { id: userId, display_name: `Участник`, avatar_url: null };
}

function handleTypingStart(userId, userObj) {
  if (!activeChat || userId === currentUserId || activeChat.type === "ai_personal") return;
  const existing = typingUsers.get(userId);
  if (existing?.timeout) window.clearTimeout(existing.timeout);
  const info = resolveActivityUser(userId, userObj);
  const timeout = window.setTimeout(() => {
    typingUsers.delete(userId);
    updateTypingIndicator();
  }, 3500);
  typingUsers.set(userId, { ...info, timeout });
  updateTypingIndicator();
}

function handleTypingStop(userId) {
  const entry = typingUsers.get(userId);
  if (entry?.timeout) window.clearTimeout(entry.timeout);
  typingUsers.delete(userId);
  updateTypingIndicator();
}

function handleVoiceRecordingStart(userId, userObj) {
  if (!activeChat || userId === currentUserId || activeChat.type === "ai_personal") return;
  const existing = recordingUsers.get(userId);
  if (existing?.timeout) window.clearTimeout(existing.timeout);
  const info = resolveActivityUser(userId, userObj);
  const timeout = window.setTimeout(() => {
    recordingUsers.delete(userId);
    updateTypingIndicator();
  }, 5500);
  recordingUsers.set(userId, { ...info, timeout });
  updateTypingIndicator();
}

function handleVoiceRecordingStop(userId) {
  const entry = recordingUsers.get(userId);
  if (entry?.timeout) window.clearTimeout(entry.timeout);
  recordingUsers.delete(userId);
  updateTypingIndicator();
}

function applyLiveUserProfileUpdate(updatedUser) {
  if (!updatedUser?.id) return;
  const uid = Number(updatedUser.id);
  for (const chat of chatItems) {
    if (chat.peer?.id === uid) {
      chat.peer.display_name = updatedUser.display_name;
      chat.peer.username = updatedUser.username;
      chat.peer.avatar_url = updatedUser.avatar_url;
    }
    if (chat.latest_message?.sender?.id === uid) {
      chat.latest_message.sender.display_name = updatedUser.display_name;
      chat.latest_message.sender.username = updatedUser.username;
      chat.latest_message.sender.avatar_url = updatedUser.avatar_url;
    }
  }
  for (const msg of messages) {
    if (msg.sender?.id === uid) {
      msg.sender.display_name = updatedUser.display_name;
      msg.sender.username = updatedUser.username;
      msg.sender.avatar_url = updatedUser.avatar_url;
    }
  }
  rememberChatList();
  renderChatList();
  if (activeChat) {
    setHeader(activeChat);
    renderMessages();
  }
}

/* ================= МОДАЛКА СОЗДАНИЯ ГРУППЫ ================= */

async function openCreateGroupModal() {
  if (activeChatModalKey === "create-group") return;
  activeChatModalKey = "create-group";
  document.querySelector("[data-chat-modal]")?.remove();
  let friendsRes;
  try {
    friendsRes = await api("/api/social/friends").catch(() => ({ friends: [] }));
  } finally {
    if (activeChatModalKey === "create-group" && !document.querySelector('[data-chat-modal="create-group"]')) {
      activeChatModalKey = null;
    }
  }
  activeChatModalKey = "create-group";

  const friends = (friendsRes.friends || []).map((item) => item.user || item);
  const selected = new Map(); // id -> user

  const backdrop = document.createElement("div");
  backdrop.className = "chat-modal-backdrop";
  backdrop.dataset.chatModal = "create-group";
  backdrop.innerHTML = `
    <div class="chat-modal-card" role="dialog" aria-modal="true" aria-label="Создать группу">
      <div class="chat-modal-head">
        <h3>Новая группа</h3>
        <button type="button" class="chat-modal-close" data-modal-close>×</button>
      </div>
      <input type="text" class="chat-modal-input" data-group-title maxlength="120" placeholder="Название группы (обязательно)">
      <textarea class="chat-modal-textarea" data-group-desc maxlength="300" placeholder="Описание группы (необязательно)"></textarea>
      <div class="chat-modal-chips" data-group-chips></div>
      <input type="search" class="chat-modal-input" data-group-search placeholder="Поиск пользователей по @username или имени...">
      <div class="chat-modal-scroll" data-group-candidates></div>
      <button type="button" class="chat-modal-btn" data-group-submit disabled>Создать группу (минимум 1 участник)</button>
    </div>
  `;
  document.body.append(backdrop);

  const titleInput = backdrop.querySelector("[data-group-title]");
  const descInput = backdrop.querySelector("[data-group-desc]");
  const searchInput = backdrop.querySelector("[data-group-search]");
  const chipsBox = backdrop.querySelector("[data-group-chips]");
  const listBox = backdrop.querySelector("[data-group-candidates]");
  const submitBtn = backdrop.querySelector("[data-group-submit]");

  
  function syncFormState() {
    chipsBox.replaceChildren();
    for (const user of selected.values()) {
      const chip = document.createElement("span");
      chip.className = "chat-modal-chip";
      chip.textContent = `${user.display_name} (@${user.username})`;
      const rm = document.createElement("button");
      rm.type = "button";
      rm.textContent = "×";
      rm.addEventListener("click", () => {
        selected.delete(user.id);
        syncFormState();
        renderCandidates(currentCandidates);
      });
      chip.append(rm);
      chipsBox.append(chip);
    }
    const ready = titleInput.value.trim().length > 0 && selected.size >= 1;
    submitBtn.disabled = !ready;
    submitBtn.textContent =
      selected.size >= 1
        ? `Создать группу (${selected.size + 1} участн.)`
        : "Создать группу (выберите от 1 чел.)";
  }

  let currentCandidates = [...friends];

  function renderCandidates(users) {
    currentCandidates = users;
    listBox.replaceChildren();
    if (!users.length) {
      const empty = document.createElement("div");
      empty.className = "chat-list-empty";
      empty.textContent = "Пользователи не найдены. Введите @username в поиске выше.";
      listBox.append(empty);
      return;
    }
    for (const user of users) {
      if (user.id === currentUserId) continue;
      const row = document.createElement("div");
      row.className = "chat-member-row";
      const info = document.createElement("div");
      info.className = "chat-member-info";
      info.append(avatar(user));
      const meta = document.createElement("div");
      meta.className = "chat-member-meta";
      const strong = document.createElement("strong");
      strong.textContent = user.display_name;
      const sub = document.createElement("span");
      sub.textContent = `@${user.username}`;
      meta.append(strong, sub);
      info.append(meta);

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      const isAdded = selected.has(user.id);
      toggleBtn.className = `chat-modal-btn is-small${isAdded ? " is-danger" : ""}`;
      toggleBtn.textContent = isAdded ? "Убрать" : "Добавить";
      toggleBtn.addEventListener("click", () => {
        if (selected.has(user.id)) selected.delete(user.id);
        else selected.set(user.id, user);
        syncFormState();
        renderCandidates(currentCandidates);
      });

      row.append(info, toggleBtn);
      listBox.append(row);
    }
  }

  let searchTimer = null;
  searchInput.addEventListener("input", () => {
    window.clearTimeout(searchTimer);
    const query = searchInput.value.trim();
    if (!query) {
      renderCandidates(friends);
      return;
    }
    searchTimer = window.setTimeout(async () => {
      try {
        const res = await api(`/api/social/search?q=${encodeURIComponent(query)}`);
        const found = (res.users || res.results || []).map((u) => u.user || u);
        renderCandidates(found);
      } catch {
        // Игнорируем промежуточные ошибки ввода
      }
    }, 250);
  });

  titleInput.addEventListener("input", syncFormState);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop || e.target.closest("[data-modal-close]")) {
      backdrop.remove();
    }
  });

  submitBtn.addEventListener("click", async () => {
    const prevLabel = submitBtn.textContent;
    submitBtn.disabled = true;
    submitBtn.textContent = "Создание...";
    try {
      const result = await api("/api/chat/groups", {
        method: "POST",
        body: {
          title: titleInput.value.trim(),
          description: descInput.value.trim() || null,
          member_ids: Array.from(selected.keys()),
        },
      });
      backdrop.remove();
      await loadChatList();
      if (result.chat) await openChat(result.chat);
      showSuccess("Группа создана.");
    } catch (error) {
      submitBtn.textContent = prevLabel;
      syncFormState();
      showError(error);
    }
  });

  renderCandidates(friends);
  titleInput.focus();
}

/* ================= МОДАЛКА УПРАВЛЕНИЯ ГРУППОЙ ================= */

function renderGroupDescription(container, description) {
  const paragraph = document.createElement("p");
  if (description) {
    paragraph.className = "chat-drawer-desc-text";
    paragraph.textContent = description;
  } else {
    paragraph.className = "chat-drawer-desc-empty";
    paragraph.textContent = "Описание группы пока не добавлено";
  }
  container.replaceChildren(paragraph);
}

function renderGroupDrawerAvatar(container, chat) {
  if (!container) return;
  container.replaceChildren();
  const fallback = (chat?.title || "Г").slice(0, 1).toUpperCase();
  if (chat?.avatar_url) {
    const img = document.createElement("img");
    img.src = chat.avatar_url;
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

async function openGroupInfoModal(chat) {
  if (chat?.is_member === false) return;
  const modalKey = `group-info:${chat.id}`;
  if (activeChatModalKey === modalKey) return;
  activeChatModalKey = modalKey;
  document.querySelector("[data-chat-modal]")?.remove();
  let membersData;
  try {
    membersData = await api(`/api/chat/${chat.id}/members`);
  } catch (error) {
    if (activeChatModalKey === modalKey) activeChatModalKey = null;
    throw error;
  }
  if (activeChatModalKey !== modalKey) return;

  let members = membersData.members || [];
  const myEntry = members.find((m) => m.user.id === currentUserId);
  const canManage = Boolean(myEntry && (myEntry.role === "owner" || myEntry.role === "admin"));

  const backdrop = document.createElement("div");
  backdrop.className = "chat-drawer-backdrop";
  backdrop.dataset.chatModal = "group-info";
  backdrop.innerHTML = `
    <aside class="chat-drawer-panel" role="dialog" aria-modal="true" aria-label="Данные группы">
      <header class="chat-drawer-header">
        <button type="button" class="chat-drawer-close" data-modal-close aria-label="Закрыть">✕</button>
        <h3>Данные группы</h3>
      </header>

      <div class="chat-drawer-scroll">
        <section class="chat-drawer-hero">
          <div class="chat-drawer-avatar" data-drawer-avatar></div>
          ${
            canManage
              ? `<button type="button" class="chat-drawer-avatar-btn" data-change-group-avatar>📷 Сменить фото</button>
                 <input type="file" accept="image/jpeg,image/png,image/webp,image/gif" data-group-avatar-file hidden>`
              : ""
          }
          <h4 class="chat-drawer-title" data-drawer-title></h4>
          <span class="chat-drawer-subtitle" data-drawer-count></span>
        </section>

        <section class="chat-drawer-section">
          <div class="chat-drawer-section-head">
            <span>Описание и название</span>
            ${canManage ? `<button type="button" class="chat-drawer-edit-toggle" data-toggle-edit-group>✎ Изменить</button>` : ""}
          </div>
          <div class="chat-drawer-desc-view" data-group-desc-view></div>
          ${
            canManage
              ? `<form class="chat-drawer-edit-form" data-group-edit-form hidden>
                   <label class="chat-drawer-label">Название группы
                     <input type="text" class="chat-modal-input" data-edit-group-title maxlength="120">
                   </label>
                   <label class="chat-drawer-label">Описание
                     <textarea class="chat-modal-textarea" data-edit-group-desc maxlength="300" placeholder="Расскажите, о чём эта группа..."></textarea>
                   </label>
                   <div class="chat-drawer-edit-actions">
                     <button type="button" class="chat-modal-btn is-small is-ghost" data-cancel-edit-group>Отмена</button>
                     <button type="submit" class="chat-modal-btn is-small" data-save-group-info>Сохранить</button>
                   </div>
                 </form>`
              : ""
          }
        </section>

        <section class="chat-drawer-section">
          <div class="chat-drawer-section-head">
            <span data-members-heading></span>
          </div>
          ${
            canManage
              ? `<div class="chat-drawer-add-box">
                   <input type="search" class="chat-modal-input" data-add-member-search placeholder="+ Добавить участника по @username или имени...">
                   <div class="chat-modal-scroll" data-add-member-results hidden></div>
                 </div>`
              : ""
          }
          <div class="chat-drawer-members" data-group-members-list></div>
        </section>

        <section class="chat-drawer-section is-danger-zone">
          <button type="button" class="chat-drawer-leave-btn" data-leave-group>Выйти из группы</button>
        </section>
      </div>
    </aside>
  `;
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add("is-open"));

  const drawerAvatar = backdrop.querySelector("[data-drawer-avatar]");
  const drawerTitle = backdrop.querySelector("[data-drawer-title]");
  const descView = backdrop.querySelector("[data-group-desc-view]");
  renderGroupDrawerAvatar(drawerAvatar, chat);
  drawerTitle.textContent = chat.title || "Группа";
  renderGroupDescription(descView, chat.description);

  const titleField = backdrop.querySelector("[data-edit-group-title]");
  const descField = backdrop.querySelector("[data-edit-group-desc]");
  if (titleField) titleField.value = chat.title || "";
  if (descField) descField.value = chat.description || "";

  const closeDrawer = () => {
    if (activeChatModalKey === modalKey) activeChatModalKey = null;
    backdrop.classList.remove("is-open");
    window.setTimeout(() => backdrop.remove(), 200);
  };

  const membersList = backdrop.querySelector("[data-group-members-list]");
  const membersHeading = backdrop.querySelector("[data-members-heading]");
  const drawerCount = backdrop.querySelector("[data-drawer-count]");

  function syncCounters() {
    membersHeading.textContent = `Участники (${members.length})`;
    drawerCount.textContent = `Группа · ${pluralMembers(members.length)}`;
  }

  function renderMembersList() {
    syncCounters();
    membersList.replaceChildren();
    const roleOrder = { owner: 0, admin: 1, member: 2 };
    const sorted = [...members].sort((a, b) => (roleOrder[a.role] ?? 9) - (roleOrder[b.role] ?? 9));

    for (const item of sorted) {
      const row = document.createElement("div");
      row.className = "chat-member-row";
      const info = document.createElement("div");
      info.className = "chat-member-info";
      info.append(avatar(item.user));
      const meta = document.createElement("div");
      meta.className = "chat-member-meta";
      const strong = document.createElement("strong");
      strong.textContent = item.user.id === currentUserId
        ? `${item.user.display_name} (Вы)`
        : item.user.display_name;
      const sub = document.createElement("span");
      sub.textContent = `@${item.user.username} · ${item.online ? "в сети" : "не в сети"}`;
      meta.append(strong, sub);
      info.append(meta);
      row.append(info);

      const right = document.createElement("div");
      right.className = "chat-member-controls";

      if (item.role === "owner") {
        const badge = document.createElement("span");
        badge.className = "chat-role-badge is-owner";
        badge.textContent = "Владелец";
        right.append(badge);
      } else if (canManage && item.user.id !== currentUserId) {
        const roleSelect = document.createElement("select");
        roleSelect.className = "chat-role-select";
        const memberOption = document.createElement("option");
        memberOption.value = "member";
        memberOption.textContent = "Участник";
        memberOption.selected = item.role === "member";
        const adminOption = document.createElement("option");
        adminOption.value = "admin";
        adminOption.textContent = "Админ";
        adminOption.selected = item.role === "admin";
        roleSelect.append(memberOption, adminOption);
        roleSelect.addEventListener("change", async () => {
          const prevRole = item.role;
          roleSelect.disabled = true;
          try {
            const res = await api(`/api/chat/${chat.id}/members/${item.user.id}/role`, {
              method: "PATCH",
              body: { role: roleSelect.value },
            });
            members = res.members || members;
            renderMembersList();
            showSuccess("Роль участника обновлена.");
          } catch (error) {
            roleSelect.value = prevRole;
            roleSelect.disabled = false;
            showError(error);
          }
        });
        right.append(roleSelect);
      } else if (item.role === "admin") {
        const badge = document.createElement("span");
        badge.className = "chat-role-badge";
        badge.textContent = "Админ";
        right.append(badge);
      }

      if (canManage && item.user.id !== currentUserId && item.role !== "owner") {
        const kickBtn = document.createElement("button");
        kickBtn.type = "button";
        kickBtn.className = "chat-kick-icon-btn";
        kickBtn.title = "Исключить из группы";
        kickBtn.textContent = "✕";
        kickBtn.addEventListener("click", async () => {
          kickBtn.disabled = true;
          try {
            await api(`/api/chat/${chat.id}/members/${item.user.id}`, { method: "DELETE" });
            members = members.filter((m) => m.user.id !== item.user.id);
            renderMembersList();
            await loadChatList();
          } catch (error) {
            kickBtn.disabled = false;
            showError(error);
          }
        });
        right.append(kickBtn);
      }

      row.append(right);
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
        const formData = new FormData();
        formData.append("file", file);
        formData.append("kind", "image");
        const uploaded = await api("/api/media/upload", {
          method: "POST",
          body: formData,
        });
        const res = await api(`/api/chat/${chat.id}`, {
          method: "PATCH",
          body: { avatar_url: uploaded.media_url },
        });
        if (res.chat) {
          Object.assign(chat, res.chat);
          if (activeChat?.id === chat.id) {
            Object.assign(activeChat, res.chat);
            setHeader(activeChat);
          }
          renderGroupDrawerAvatar(drawerAvatar, res.chat);
        }
        await loadChatList();
        showSuccess("Аватарка группы обновлена.");
      } catch (error) {
        showError(error);
      } finally {
        avatarInput.value = "";
        avatarBtn.disabled = false;
      }
    });

    const editToggle = backdrop.querySelector("[data-toggle-edit-group]");
    const editForm = backdrop.querySelector("[data-group-edit-form]");
    const cancelEditBtn = backdrop.querySelector("[data-cancel-edit-group]");

    editToggle?.addEventListener("click", () => {
      const opening = editForm.hidden;
      editForm.hidden = !opening;
      descView.hidden = opening;
      editToggle.textContent = opening ? "Закрыть" : "✎ Изменить";
    });

    cancelEditBtn?.addEventListener("click", () => {
      editForm.hidden = true;
      descView.hidden = false;
      editToggle.textContent = "✎ Изменить";
    });

    editForm?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const saveBtn = backdrop.querySelector("[data-save-group-info]");
      saveBtn.disabled = true;
      try {
        const newTitle = backdrop.querySelector("[data-edit-group-title]").value.trim();
        const newDesc = backdrop.querySelector("[data-edit-group-desc]").value.trim();
        const res = await api(`/api/chat/${chat.id}`, {
          method: "PATCH",
          body: { title: newTitle, description: newDesc },
        });
        if (res.chat) {
          Object.assign(chat, res.chat);
          if (activeChat?.id === chat.id) {
            Object.assign(activeChat, res.chat);
            setHeader(activeChat);
          }
          drawerTitle.textContent = res.chat.title || "Группа";
          renderGroupDrawerAvatar(drawerAvatar, res.chat);
          renderGroupDescription(descView, res.chat.description);
        }
        editForm.hidden = true;
        descView.hidden = false;
        editToggle.textContent = "✎ Изменить";
        await loadChatList();
        showSuccess("Данные группы сохранены.");
      } catch (error) {
        showError(error);
      } finally {
        saveBtn.disabled = false;
      }
    });

    const addSearch = backdrop.querySelector("[data-add-member-search]");
    const addResults = backdrop.querySelector("[data-add-member-results]");
    let addTimer = null;
    addSearch?.addEventListener("input", () => {
      window.clearTimeout(addTimer);
      const q = addSearch.value.trim().replace(/^@/, "");
      if (!q) {
        addResults.hidden = true;
        addResults.replaceChildren();
        return;
      }
      addTimer = window.setTimeout(async () => {
        try {
          const res = await api(`/api/social/search?q=${encodeURIComponent(q)}`);
          const rawList = Array.isArray(res) ? res : (res.users || res.results || []);
          const existingIds = new Set(members.map((m) => m.user.id));
          const candidates = rawList
            .map((u) => u.user || u)
            .filter((u) => u && !existingIds.has(u.id) && !(u.username || "").toLowerCase().includes("gemini"));
          addResults.hidden = false;
          addResults.replaceChildren();
          if (!candidates.length) {
            const emptyMsg = document.createElement("div");
            emptyMsg.className = "chat-list-empty";
            emptyMsg.textContent = "Никого не найдено";
            addResults.replaceChildren(emptyMsg);
            return;
          }
          for (const candidate of candidates) {
            const r = document.createElement("div");
            r.className = "chat-member-row";
            const info = document.createElement("div");
            info.className = "chat-member-info";
            info.append(avatar(candidate));
            const meta = document.createElement("div");
            meta.className = "chat-member-meta";
            const strong = document.createElement("strong");
            strong.textContent = candidate.display_name;
            const sub = document.createElement("span");
            sub.textContent = `@${candidate.username}`;
            meta.append(strong, sub);
            info.append(meta);
            r.append(info);

            const addBtn = document.createElement("button");
            addBtn.type = "button";
            addBtn.className = "chat-modal-btn is-small";
            addBtn.textContent = "Добавить";
            addBtn.addEventListener("click", async () => {
              addBtn.disabled = true;
              try {
                const updated = await api(`/api/chat/${chat.id}/members`, {
                  method: "POST",
                  body: { user_ids: [candidate.id] },
                });
                members = updated.members || members;
                addSearch.value = "";
                addResults.hidden = true;
                addResults.replaceChildren();
                renderMembersList();
                await loadChatList();
                showSuccess(`${candidate.display_name} добавлен(а) в группу.`);
              } catch (error) {
                addBtn.disabled = false;
                showError(error);
              }
            });
            r.append(addBtn);
            addResults.append(r);
          }
        } catch {
          // Игнорируем промежуточную ошибку ввода
        }
      }, 250);
    });
  }

  backdrop.querySelector("[data-leave-group]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await api(`/api/chat/${chat.id}/members/${currentUserId}`, { method: "DELETE" });
      closeDrawer();
      chat.is_member = false;
      const listEntry = chatItems.find((item) => item.id === chat.id);
      if (listEntry) listEntry.is_member = false;
      if (activeChat?.id === chat.id) {
        activeChat.is_member = false;
        setHeader(activeChat);
        clearActivityIndicators();
      }
      await loadChatList();
    } catch (error) {
      btn.disabled = false;
      showError(error);
    }
  });

  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop || e.target.closest("[data-modal-close]")) {
      activeChatModalKey = null;
      backdrop.remove();
    }
  });

  renderMembersList();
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
    handleTypingStart(payload.user_id, payload.user);
  } else if (payload.type === "chat.typing.stop" && activeChat?.id === payload.chat_id) {
    handleTypingStop(payload.user_id);
  } else if (payload.type === "chat.voice_recording" && activeChat?.id === payload.chat_id) {
    handleVoiceRecordingStart(payload.user_id, payload.user);
  } else if (payload.type === "chat.voice_recording.stop" && activeChat?.id === payload.chat_id) {
    handleVoiceRecordingStop(payload.user_id);
  } else if (
    payload.type === "chat.group.created" ||
    payload.type === "chat.group.updated"
  ) {
    scheduleChatListRefresh();
  } else if (payload.type === "chat.group.member_removed") {
    if (payload.user_id === currentUserId) {
      const targetChat = chatItems.find((c) => c.id === payload.chat_id);
      if (targetChat) targetChat.is_member = false;
      if (activeChat?.id === payload.chat_id) {
        activeChat.is_member = false;
        setHeader(activeChat);
        clearActivityIndicators();
        document.querySelector('[data-chat-modal="group-info"]')?.remove();
      }
    }
    scheduleChatListRefresh();
  } else if (payload.type === "user.role.updated") {
      document.dispatchEvent(new CustomEvent("pulsechat:role-updated", { detail: payload }));
    } else if (payload.type === "user.profile.updated" && payload.user) {
      applyLiveUserProfileUpdate(payload.user);
    } else if (payload.type === "ai.stream.start" && activeChat?.id === payload.chat_id) {const placeholder = {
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
  } else if (payload.type === "chat.cleared") {
    chatHistoryCache.delete(payload.chat_id);
    if (activeChat?.id === payload.chat_id) {
      messages = [];
      activeHasMore = false;
      renderMessages();
    }
    scheduleChatListRefresh();
  }
    
}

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
  clearActivityIndicators();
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

function initSidebarSearch() {
  const input = document.querySelector(".search-box input");
  const sidebar = document.querySelector("aside.sidebar");
  if (!input || !sidebar) return;

  const resultsBox = document.createElement("div");
  resultsBox.className = "sidebar-search-results";
  resultsBox.style.cssText =
    "display:none; flex-direction:column; gap:6px; padding:8px 12px; border-bottom:1px solid rgba(255,255,255,0.08); max-height:320px; overflow-y:auto;";
  sidebar.insertBefore(resultsBox, input.closest(".sidebar-control-row").nextSibling);

  let timer = null;

  const clearSearch = () => {
    input.value = "";
    resultsBox.style.display = "none";
    resultsBox.innerHTML = "";
  };

  input.addEventListener("input", () => {
    const q = input.value.trim().replace(/^@/, "");
    window.clearTimeout(timer);

    if (!q) {
      resultsBox.style.display = "none";
      resultsBox.innerHTML = "";
      return;
    }

    timer = window.setTimeout(async () => {
      try {
        const qLow = q.toLocaleLowerCase("ru");

        const matchedGroups = (chatItems || []).filter((chat) => {
          if (chat.type !== "group") return false;
          const title = (chat.title || "").toLocaleLowerCase("ru");
          const desc = (chat.description || "").toLocaleLowerCase("ru");
          return title.includes(qLow) || desc.includes(qLow);
        });

        const rawUsers = await api(`/api/social/search?q=${encodeURIComponent(q)}`).catch(() => []);
        const matchedUsers = rawUsers.filter((u) => {
          const uname = (u.username || "").toLowerCase();
          const dname = (u.display_name || "").toLowerCase();
          return !uname.includes("gemini") && !dname.includes("gemini");
        });

        resultsBox.innerHTML = "";
        resultsBox.style.display = "flex";

        if (!matchedGroups.length && !matchedUsers.length) {
          const empty = document.createElement("div");
          empty.style.cssText = "opacity:0.6; font-size:13px;";
          empty.textContent = "Никого и ничего не найдено";
          resultsBox.replaceChildren(empty);
          return;
        }

        const createSearchResultButton = (titleText, subtitleText, onClick) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.style.cssText =
            "display:flex; flex-direction:column; align-items:flex-start; padding:8px 10px; border-radius:10px; border:none; background:rgba(255,255,255,0.06); color:inherit; cursor:pointer; text-align:left;";
          const strong = document.createElement("strong");
          strong.textContent = titleText;
          const span = document.createElement("span");
          span.style.cssText = "opacity:0.65; font-size:12px;";
          span.textContent = subtitleText;
          btn.append(strong, span);
          btn.addEventListener("click", onClick);
          return btn;
        };

        if (matchedGroups.length) {
          const label = document.createElement("div");
          label.textContent = "ГРУППЫ";
          label.style.cssText = "font-size:11px; opacity:0.5; letter-spacing:0.05em; margin-top:2px;";
          resultsBox.appendChild(label);

          matchedGroups.forEach((group) => {
            const sub = group.description || `${group.member_count || ""} участн.`.trim();
            resultsBox.appendChild(
              createSearchResultButton(group.title || "Группа", sub, async () => {
                clearSearch();
                await openChat(group);
              })
            );
          });
        }

        if (matchedUsers.length) {
          const label = document.createElement("div");
          label.textContent = "ЛЮДИ";
          label.style.cssText = "font-size:11px; opacity:0.5; letter-spacing:0.05em; margin-top:4px;";
          resultsBox.appendChild(label);

          matchedUsers.forEach((user) => {
            resultsBox.appendChild(
              createSearchResultButton(user.display_name || "", `@${user.username || ""}`, async () => {
                clearSearch();
                await window.PulseChat.openDirectChat(user.id);
              })
            );
          });
        }
      } catch (err) {
        resultsBox.style.display = "flex";
        const errDiv = document.createElement("div");
        errDiv.style.cssText = "color:#ff7b7b; font-size:13px;";
        errDiv.textContent = "Ошибка поиска";
        resultsBox.replaceChildren(errDiv);
      }
    }, 300);
  });
}

function initialize() {
  if (!window.PulseCore || !document.querySelector('[data-slot="main-workspace"]')) return;
  registerViews();
  document.addEventListener("storage", syncSocket);
  tokenPoll = window.setInterval(syncSocket, 1500);
  syncSocket();
  initSidebarSearch();
  window.PulseChat = {
    notifyVoiceRecording(isRecording) {
      if (voiceRecordingKeepalive) {
        window.clearInterval(voiceRecordingKeepalive);
        voiceRecordingKeepalive = null;
      }
      if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
      if (activeChat.type === "ai_personal" || activeChat.is_member === false) return;
      const sendVoiceEvent = () => {
        if (!activeChat || !socket || socket.readyState !== WebSocket.OPEN) return;
        socket.send({
          type: isRecording ? "chat.voice_recording" : "chat.voice_recording.stop",
          chat_id: activeChat.id,
        });
      };
      sendVoiceEvent();
      if (isRecording) {
        voiceRecordingKeepalive = window.setInterval(sendVoiceEvent, 2500);
      }
    },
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
    refreshChats: () => loadChatList().catch(showError),
  };
  window.addEventListener("beforeunload", () => {
    window.clearInterval(tokenPoll);
    window.clearInterval(voiceRecordingKeepalive);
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

