const TOKEN_KEY = "pulsechat_access_token";
const IMAGE_TYPES = new Set(["image/jpeg", "image/png", "image/webp", "image/gif"]);
const VIDEO_TYPES = new Set(["video/mp4", "video/webm"]);
const IMAGE_LIMIT = 10 * 1024 * 1024;
const VIDEO_LIMIT = 30 * 1024 * 1024;
const VOICE_LIMIT = 10 * 1024 * 1024;

let toolsRoot = null;
let lightbox = null;
let lightboxImage = null;
let lightboxExtraAction = null;
let lightboxExtraButton = null;
let lightboxUrl = null;
let stickerLightbox = null;
let lightboxScale = 1;
let lightboxX = 0;
let lightboxY = 0;
let dragPosition = null;
let stickerCache = null;
let selectedMedia = null;
let mediaRecorder = null;
let recordingStream = null;
let recordingChunks = [];
let recordingInterval = null;
let recordingStartedAt = 0;
let recordingAction = "cancel";
let recordingChatId = null;
let activeVoiceAudio = null;
let voiceAnimationFrame = null;
let seekPointer = null;

function showToast(message, type = "error") {
  window.PulseCore?.showToast({ message, type });
}

function getToken() {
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

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await window.PulseCore.apiFetch(path, {
    ...options,
    headers,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(
      typeof payload.detail === "string"
        ? payload.detail
        : `Не удалось выполнить запрос (${response.status}).`,
    );
  }
  return payload;
}

function createElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function buildTools() {
  window.PulseCore.registerSlot(
    "chat-input-tools",
    `<div class="media-input-tools" data-media-tools>
      <div class="media-normal-controls" data-media-normal-controls>
        <input class="media-file-input" data-media-file type="file" accept="image/*,video/mp4,video/webm">
        <button type="button" class="media-tool-button" data-media-action="attach" aria-label="Прикрепить фото или видео" title="Фото или видео">📎</button>
        <button type="button" class="media-tool-button" data-media-action="stickers" aria-label="Открыть стикеры" aria-expanded="false" title="Стикеры">😊</button>
        <button type="button" class="media-tool-button" data-media-action="record" aria-label="Записать голосовое сообщение" title="Голосовое сообщение">🎤</button>
      </div>
      <div class="media-sticker-popover" data-media-stickers hidden role="dialog" aria-label="Стикеры">
        <div class="media-popover-heading">Стикеры <span>Pulse Reactions</span></div>
        <div class="media-sticker-grid" data-media-sticker-grid></div>
      </div>
      <section class="media-file-preview" data-media-preview hidden aria-label="Предпросмотр вложения">
        <h3 class="media-preview-title" data-media-preview-title></h3>
        <div class="media-preview-content" data-media-preview-content></div>
        <textarea class="media-preview-caption" data-media-caption maxlength="10000" rows="2" placeholder="Добавить подпись..."></textarea>
        <div class="media-preview-actions">
          <button type="button" class="media-secondary-button" data-media-preview-action="cancel">Отмена</button>
          <button type="button" class="media-primary-button" data-media-preview-action="send" data-network-mutation>Отправить</button>
        </div>
      </section>
      <section class="media-recorder-panel" data-media-recorder hidden aria-label="Запись голосового сообщения">
        <span class="media-recording-indicator" aria-hidden="true"></span>
        <time class="media-recording-time" data-media-recording-time>00:00</time>
        <div class="media-recorder-actions">
          <button type="button" class="media-secondary-button media-cancel-recording" data-media-record-action="cancel">Отмена</button>
          <button type="button" class="media-primary-button" data-media-record-action="send" data-network-mutation>Отправить</button>
        </div>
      </section>
    </div>`,
    { order: 20 },
  );
  toolsRoot = document.querySelector("[data-media-tools]");
  if (!toolsRoot) throw new Error("Не удалось подключить инструменты медиа.");
  toolsRoot.addEventListener("click", handleToolsClick);
  toolsRoot.querySelector("[data-media-file]").addEventListener("change", (event) => {
    const [file] = event.currentTarget.files || [];
    if (file) showFilePreview(file);
    event.currentTarget.value = "";
  });
  toolsRoot.querySelector("[data-media-preview-action='cancel']").addEventListener("click", clearFilePreview);
  toolsRoot.querySelector("[data-media-preview-action='send']").addEventListener("click", () => {
    sendFilePreview().catch((error) => showToast(error.message));
  });
  toolsRoot.querySelectorAll("[data-media-record-action]").forEach((button) => {
    button.addEventListener("click", () => {
      stopRecording(button.dataset.mediaRecordAction);
    });
  });
}

function buildLightbox() {
  lightbox = createElement("div", "media-lightbox");
  lightbox.hidden = true;
  lightbox.setAttribute("role", "dialog");
  lightbox.setAttribute("aria-modal", "true");
  lightbox.setAttribute("aria-label", "Просмотр изображения");
  const toolbar = createElement("div", "media-lightbox-toolbar");
  const definitions = [
    ["zoom-out", "−", "Уменьшить"],
    ["reset", "100%", "Сбросить масштаб"],
    ["zoom-in", "+", "Увеличить"],
    ["download", "Скачать", "Скачать изображение"],
    ["extra_action", "Подробнее","Открыть профиль"],
    ["close", "✕", "Закрыть просмотр"],
  ];
  for (const [action, label, title] of definitions) {
    const button = createElement("button", "", label);
    button.type = "button";
    button.dataset.lightboxAction = action;
    button.title = title;
    button.setAttribute("aria-label", title);
    toolbar.append(button);
  }
  lightboxExtraButton = toolbar.querySelector('[data-lightbox-action="extra-action"]');
  if (lightboxExtraButton) lightboxExtraButton.hidden = true;
  lightboxImage = createElement("img", "media-lightbox-image");
  lightboxImage.alt = "Полноразмерное изображение";
  lightbox.append(toolbar, lightboxImage);
  lightbox.addEventListener("click", (event) => {
    if (event.target === lightbox) closeLightbox();
  });
  lightbox.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      adjustZoom(event.deltaY < 0 ? 0.25 : -0.25);
    },
    { passive: false },
  );
  lightboxImage.addEventListener("dblclick", () => {
    setZoom(lightboxScale === 1 ? 2 : 1);
  });
  lightboxImage.addEventListener("pointerdown", (event) => {
    if (lightboxScale <= 1) return;
    dragPosition = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      offsetX: lightboxX,
      offsetY: lightboxY,
    };
    lightboxImage.classList.add("is-dragging");
    lightboxImage.setPointerCapture(event.pointerId);
  });
  lightboxImage.addEventListener("pointermove", (event) => {
    if (!dragPosition || event.pointerId !== dragPosition.pointerId) return;
    lightboxX = dragPosition.offsetX + event.clientX - dragPosition.x;
    lightboxY = dragPosition.offsetY + event.clientY - dragPosition.y;
    updateLightboxTransform();
  });
  const stopDragging = () => {
    dragPosition = null;
    lightboxImage.classList.remove("is-dragging");
  };
  lightboxImage.addEventListener("pointerup", stopDragging);
  lightboxImage.addEventListener("pointercancel", stopDragging);
  document.body.append(lightbox);
}

function buildStickerLightbox() {
  stickerLightbox = createElement("div", "media-sticker-lightbox");
  stickerLightbox.hidden = true;
  stickerLightbox.setAttribute("role", "dialog");
  stickerLightbox.setAttribute("aria-modal", "true");
  stickerLightbox.setAttribute("aria-label", "Просмотр стикера");
  const content = createElement("div", "media-sticker-lightbox-content");
  const close = createElement("button", "media-sticker-lightbox-close", "×");
  close.type = "button";
  close.dataset.stickerLightboxClose = "";
  close.setAttribute("aria-label", "Закрыть просмотр стикера");
  const image = createElement("img", "media-sticker-lightbox-image");
  image.alt = "Стикер";
  image.dataset.stickerLightboxImage = "";
  const caption = createElement("p", "media-sticker-lightbox-caption", "Стикер из беседы");
  const resend = createElement("button", "media-primary-button", "Отправить в этот чат");
  resend.type = "button";
  resend.dataset.stickerLightboxResend = "";
  content.append(close, image, caption, resend);
  stickerLightbox.append(content);
  stickerLightbox.addEventListener("click", (event) => {
    if (event.target === stickerLightbox || event.target.closest("[data-sticker-lightbox-close]")) {
      closeStickerLightbox();
    } else if (event.target.closest("[data-sticker-lightbox-resend]")) {
      const stickerUrl = image.dataset.stickerUrl;
      const chatId = Number(image.dataset.chatId);
      if (!stickerUrl || !chatId || !window.PulseChat?.sendMediaMessage) return;
      window.PulseChat.sendMediaMessage("sticker", stickerUrl, "", chatId)
        .then(() => closeStickerLightbox())
        .catch((error) => showToast(error.message));
    }
  });
  document.body.append(stickerLightbox);
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const wholeSeconds = Math.floor(seconds);
  return `${Math.floor(wholeSeconds / 60)}:${String(wholeSeconds % 60).padStart(2, "0")}`;
}

function updateVoicePlayer(audio) {
  const player = audio.closest("[data-voice-player]");
  if (!player) return;
  const toggle = player.querySelector("[data-voice-toggle]");
  const recordedDuration = Number(audio.dataset.durationSeconds);
  const duration = Number.isFinite(audio.duration) && audio.duration > 0
    ? audio.duration
    : Number.isFinite(recordedDuration) && recordedDuration > 0
      ? recordedDuration
      : 0;
  const current = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
  const percentage = duration ? Math.min(100, (current / duration) * 100) : 0;
  player.querySelector("[data-voice-progress]").style.width = `${percentage}%`;
  player.querySelector("[data-voice-current]").textContent = formatDuration(current);
  player.querySelector("[data-voice-duration]").textContent = formatDuration(duration);
  const isPlaying = !audio.paused && !audio.ended;
  toggle.textContent = isPlaying ? "Ⅱ" : "▶";
  toggle.setAttribute(
    "aria-label",
    isPlaying ? "Приостановить голосовое сообщение" : "Воспроизвести голосовое сообщение",
  );
}

function probeVoiceDuration(audio) {
  const savedDuration = Number(audio.dataset.durationSeconds);
  if (Number.isFinite(savedDuration) && savedDuration > 0) return;
  if (Number.isFinite(audio.duration) && audio.duration > 0) {
    audio.dataset.durationSeconds = String(audio.duration);
    updateVoicePlayer(audio);
    return;
  }
  if (audio.duration !== Infinity || audio.dataset.durationProbe || !audio.paused) return;
  const originalTime = audio.currentTime;
  audio.dataset.durationProbe = "started";
  const restorePosition = () => {
    if (Number.isFinite(originalTime) && audio.currentTime !== originalTime) {
      try {
        audio.currentTime = originalTime;
      } catch {
        audio.dataset.durationProbe = "failed";
      }
    }
  };
  const handleDurationChange = () => {
    if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
    audio.dataset.durationSeconds = String(audio.duration);
    audio.dataset.durationProbe = "complete";
    audio.removeEventListener("durationchange", handleDurationChange);
    restorePosition();
    updateVoicePlayer(audio);
  };
  audio.addEventListener("durationchange", handleDurationChange);
  try {
    audio.currentTime = 1e101;
  } catch {
    audio.removeEventListener("durationchange", handleDurationChange);
    audio.dataset.durationProbe = "failed";
    restorePosition();
    return;
  }
  window.setTimeout(() => {
    if (audio.dataset.durationProbe !== "started") return;
    audio.removeEventListener("durationchange", handleDurationChange);
    audio.dataset.durationProbe = "failed";
    restorePosition();
  }, 1000);
}

function updateVoiceAnimation() {
  if (!activeVoiceAudio || activeVoiceAudio.paused || activeVoiceAudio.ended) {
    voiceAnimationFrame = null;
    return;
  }
  updateVoicePlayer(activeVoiceAudio);
  voiceAnimationFrame = window.requestAnimationFrame(updateVoiceAnimation);
}

function toggleVoice(button) {
  const player = button.closest("[data-voice-player]");
  const audio = player?.querySelector("[data-voice-audio]");
  if (!audio) return;
  if (audio.paused) {
    audio.play().catch(() => showToast("Не удалось воспроизвести голосовое сообщение."));
  } else {
    audio.pause();
  }
}

function seekVoice(event, track) {
  const audio = track.closest("[data-voice-player]")?.querySelector("[data-voice-audio]");
  const duration = audio && Number.isFinite(audio.duration) && audio.duration > 0
    ? audio.duration
    : Number(audio?.dataset.durationSeconds);
  if (!audio || !Number.isFinite(duration) || duration <= 0) return;
  const bounds = track.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width));
  audio.currentTime = ratio * duration;
  updateVoicePlayer(audio);
}

function handleDocumentClick(event) {
  const sticker = event.target.closest("[data-media-sticker-lightbox]");
  if (sticker && sticker instanceof HTMLImageElement) {
    openStickerLightbox(sticker);
    return;
  }
  const image = event.target.closest("[data-media-lightbox]");
  if (image && image instanceof HTMLImageElement) {
    openLightbox(image.src);
    return;
  }
  const voiceToggle = event.target.closest("[data-voice-toggle]");
  if (voiceToggle) {
    toggleVoice(voiceToggle);
    return;
  }
  const seekTrack = event.target.closest("[data-voice-seek]");
  if (seekTrack && event.detail === 0) {
    seekVoice(event, seekTrack);
    return;
  }
  const lightboxButton = event.target.closest("[data-lightbox-action]");
  if (lightboxButton) {
    handleLightboxAction(lightboxButton.dataset.lightboxAction).catch((error) => {
      showToast(error.message);
    });
  }
}

function handleSeekPointerDown(event) {
  const track = event.target.closest("[data-voice-seek]");
  if (!track || event.button !== 0) return;
  const audio = track.closest("[data-voice-player]")?.querySelector("[data-voice-audio]");
  const duration = audio && Number.isFinite(audio.duration) && audio.duration > 0
    ? audio.duration
    : Number(audio?.dataset.durationSeconds);
  if (!audio || !Number.isFinite(duration) || duration <= 0) return;
  event.preventDefault();
  seekPointer = { id: event.pointerId, track };
  track.setPointerCapture?.(event.pointerId);
  seekVoice(event, track);
}

function handleSeekPointerMove(event) {
  if (!seekPointer || event.pointerId !== seekPointer.id) return;
  seekVoice(event, seekPointer.track);
}

function handleSeekPointerEnd(event) {
  if (!seekPointer || event.pointerId !== seekPointer.id) return;
  seekPointer = null;
}

function handleDocumentKeydown(event) {
  if (event.key === "Escape") {
    if (lightbox && !lightbox.hidden) closeLightbox();
    if (stickerLightbox && !stickerLightbox.hidden) closeStickerLightbox();
    closeStickerPopover();
  } else if (
    (event.key === "Enter" || event.key === " ") &&
    event.target instanceof HTMLImageElement &&
    event.target.hasAttribute("data-media-lightbox")
  ) {
    event.preventDefault();
    openLightbox(event.target.src);
  } else if (
    (event.key === "Enter" || event.key === " ") &&
    event.target instanceof HTMLImageElement &&
    event.target.hasAttribute("data-media-sticker-lightbox")
  ) {
    event.preventDefault();
    openStickerLightbox(event.target);
  }
}

function openStickerLightbox(sticker) {
  const image = stickerLightbox.querySelector("[data-sticker-lightbox-image]");
  image.src = sticker.src;
  image.dataset.stickerUrl = sticker.src;
  image.dataset.chatId = sticker.dataset.chatId || "";
  stickerLightbox.hidden = false;
  document.body.classList.add("media-lightbox-open");
  stickerLightbox.querySelector("[data-sticker-lightbox-close]").focus();
}

function closeStickerLightbox() {
  if (!stickerLightbox || stickerLightbox.hidden) return;
  stickerLightbox.hidden = true;
  if (!lightbox || lightbox.hidden) document.body.classList.remove("media-lightbox-open");
}

function openLightbox(url, options = {}) {
  if (!url || !lightbox || !lightboxImage) return;
  lightboxUrl = url;
  lightboxImage.src = url;
  lightboxExtraAction = typeof options.onAction === "function" ? options.onAction : null;
  if (lightboxExtraButton) {
    if (lightboxExtraAction) {
      lightboxExtraButton.textContent = options.actionLabel || "Подробнее";
      lightboxExtraButton.hidden = false;
    } else {
      lightboxExtraButton.hidden = true;
    }
  }
  lightbox.hidden = false;
  document.body.classList.add("media-lightbox-open");
  setZoom(1);
  lightbox.querySelector('[data-lightbox-action="close"]').focus();
}

function closeLightbox() {
  if (!lightbox || lightbox.hidden) return;
  lightbox.hidden = true;
  lightboxImage.removeAttribute("src");
  lightboxUrl = null;
  lightboxExtraAction = null;
  if (lightboxExtraButton) lightboxExtraButton.hidden = true;
  if (!stickerLightbox || stickerLightbox.hidden) document.body.classList.remove("media-lightbox-open");
  setZoom(1);
}

function setZoom(scale) {
  lightboxScale = Math.max(1, Math.min(4, scale));
  if (lightboxScale === 1) {
    lightboxX = 0;
    lightboxY = 0;
  }
  lightboxImage.classList.toggle("is-zoomed", lightboxScale > 1);
  updateLightboxTransform();
}

function adjustZoom(delta) {
  setZoom(Math.round((lightboxScale + delta) * 100) / 100);
}

function updateLightboxTransform() {
  lightboxImage.style.transform =
    `translate3d(${lightboxX}px, ${lightboxY}px, 0) scale(${lightboxScale})`;
}

async function handleLightboxAction(action) {
  if (action === "close") {
    closeLightbox();
  } else if (action === "reset") {
    setZoom(1);
  } else if (action === "zoom-in") {
    adjustZoom(0.25);
  } else if (action === "zoom-out") {
    adjustZoom(-0.25);
  } else if (action === "download") {
    if (!lightboxUrl) return;
    const response = await fetch(lightboxUrl);
    if (!response.ok) throw new Error("Не удалось скачать изображение.");
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = createElement("a");
    link.href = objectUrl;
    const fileName = new URL(lightboxUrl, window.location.href).pathname.split("/").pop();
    link.download = fileName ? decodeURIComponent(fileName) : "pulsechat-image";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  }else if (action === "extra-action") {
    const callback = lightboxExtraAction;
    closeLightbox();
    if (callback) callback();
  }
  
}

function handleAudioEvent(event) {
  const audio = event.target;
  if (!(audio instanceof HTMLAudioElement) || !audio.hasAttribute("data-voice-audio")) return;
  if (event.type === "loadedmetadata" || event.type === "durationchange") {
    probeVoiceDuration(audio);
  }
  if (event.type === "play") {
    if (activeVoiceAudio && activeVoiceAudio !== audio) activeVoiceAudio.pause();
    activeVoiceAudio = audio;
    if (voiceAnimationFrame) window.cancelAnimationFrame(voiceAnimationFrame);
    updateVoiceAnimation();
  } else if (event.type === "ended") {
    audio.currentTime = 0;
    if (activeVoiceAudio === audio) activeVoiceAudio = null;
    if (voiceAnimationFrame) window.cancelAnimationFrame(voiceAnimationFrame);
    voiceAnimationFrame = null;
  } else if (event.type === "error") {
    if (activeVoiceAudio === audio) activeVoiceAudio = null;
    if (voiceAnimationFrame) window.cancelAnimationFrame(voiceAnimationFrame);
    voiceAnimationFrame = null;
    if (!audio.dataset.loadErrorShown) {
      audio.dataset.loadErrorShown = "true";
      showToast("Не удалось загрузить голосовое сообщение.");
    }
  } else if (
    event.type === "pause" &&
    activeVoiceAudio === audio
  ) {
    activeVoiceAudio = null;
    if (voiceAnimationFrame) window.cancelAnimationFrame(voiceAnimationFrame);
    voiceAnimationFrame = null;
  }
  updateVoicePlayer(audio);
}

async function loadStickers() {
  if (stickerCache) return stickerCache;
  const result = await api("/api/media/stickers");
  stickerCache = result.stickers || [];
  return stickerCache;
}

async function toggleStickerPopover(button) {
  const popover = toolsRoot.querySelector("[data-media-stickers]");
  if (!popover.hidden) {
    closeStickerPopover();
    return;
  }
  try {
    const stickers = await loadStickers();
    const grid = popover.querySelector("[data-media-sticker-grid]");
    grid.replaceChildren();
    for (const sticker of stickers) {
      const choice = createElement("button", "media-sticker-choice");
      choice.type = "button";
      choice.title = sticker.title;
      choice.setAttribute("aria-label", sticker.title);
      choice.dataset.stickerUrl = sticker.url;
      const image = createElement("img");
      image.src = sticker.url;
      image.alt = "";
      const label = createElement("span", "", sticker.title);
      choice.append(image, label);
      choice.addEventListener("click", () => {
        sendSticker(sticker).catch((error) => showToast(error.message));
      });
      grid.append(choice);
    }
    popover.hidden = false;
    button.setAttribute("aria-expanded", "true");
  } catch (error) {
    showToast(error.message);
  }
}

function closeStickerPopover() {
  const popover = toolsRoot?.querySelector("[data-media-stickers]");
  if (!popover || popover.hidden) return;
  popover.hidden = true;
  toolsRoot.querySelector('[data-media-action="stickers"]')?.setAttribute("aria-expanded", "false");
}

async function sendSticker(sticker) {
  if (!window.PulseChat?.getActiveChatId()) {
    showToast("Сначала выберите беседу.");
    return;
  }
  closeStickerPopover();
  const chatId = window.PulseChat.getActiveChatId();
  await window.PulseChat.sendMediaMessage("sticker", sticker.url, "", chatId);
}

function inferFileKind(file) {
  if (IMAGE_TYPES.has(file.type)) return "image";
  if (VIDEO_TYPES.has(file.type)) return "video";
  return null;
}

function showFilePreview(file) {
  const kind = inferFileKind(file);
  if (!kind) {
    showToast("Выберите изображение или видео в поддерживаемом формате.");
    return;
  }
  const limit = kind === "image" ? IMAGE_LIMIT : VIDEO_LIMIT;
  if (file.size > limit) {
    showToast(`Размер файла превышает допустимый лимит (${limit / 1024 / 1024} МБ).`);
    return;
  }
  if (!window.PulseChat?.getActiveChatId()) {
    showToast("Сначала выберите беседу.");
    return;
  }

  clearFilePreview();
  const preview = toolsRoot.querySelector("[data-media-preview]");
  const previewContent = preview.querySelector("[data-media-preview-content]");
  const objectUrl = URL.createObjectURL(file);
  const mediaElement = createElement(kind === "image" ? "img" : "video");
  mediaElement.src = objectUrl;
  mediaElement.alt = kind === "image" ? "Предпросмотр изображения" : "";
  if (kind === "video") {
    mediaElement.controls = true;
    mediaElement.preload = "metadata";
  }
  previewContent.replaceChildren(mediaElement);
  preview.querySelector("[data-media-preview-title]").textContent =
    kind === "image" ? "Фото готово к отправке" : "Видео готово к отправке";
  preview.querySelector("[data-media-caption]").value = "";
  preview.hidden = false;
  selectedMedia = {
    file,
    kind,
    objectUrl,
    uploaded: null,
    chatId: window.PulseChat.getActiveChatId(),
  };
  closeStickerPopover();
}

function clearFilePreview() {
  if (selectedMedia?.objectUrl) URL.revokeObjectURL(selectedMedia.objectUrl);
  selectedMedia = null;
  const preview = toolsRoot?.querySelector("[data-media-preview]");
  if (preview) {
    preview.hidden = true;
    preview.querySelector("[data-media-preview-content]").replaceChildren();
  }
}

async function uploadMediaFile(file, kind) {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("kind", kind);
  return api("/api/media/upload", { method: "POST", body: formData });
}

async function sendFilePreview() {
  if (!selectedMedia) return;
  const media = selectedMedia;
  const sendButton = toolsRoot.querySelector('[data-media-preview-action="send"]');
  const cancelButton = toolsRoot.querySelector('[data-media-preview-action="cancel"]');
  sendButton.disabled = true;
  cancelButton.disabled = true;
  try {
    media.uploaded ||= await uploadMediaFile(media.file, media.kind);
    const caption = toolsRoot.querySelector("[data-media-caption]").value.trim();
    await window.PulseChat.sendMediaMessage(
      media.kind,
      media.uploaded.media_url,
      caption,
      media.chatId,
    );
    if (selectedMedia === media) clearFilePreview();
  } finally {
    sendButton.disabled = false;
    cancelButton.disabled = false;
  }
}

function handleToolsClick(event) {
  const button = event.target.closest("[data-media-action]");
  if (!button) return;
  const action = button.dataset.mediaAction;
  if (action === "attach") {
    toolsRoot.querySelector("[data-media-file]").click();
  } else if (action === "stickers") {
    toggleStickerPopover(button).catch((error) => showToast(error.message));
  } else if (action === "record") {
    startRecording().catch((error) => {
      showToast(error.message || "Не удалось получить доступ к микрофону.");
      finishRecordingUi();
    });
  }
}

function formatTimer(milliseconds) {
  const seconds = Math.floor(milliseconds / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

async function startRecording() {
  if (!window.PulseChat?.getActiveChatId()) {
    showToast("Сначала выберите беседу.");
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    throw new Error("Запись голоса недоступна в этом браузере или соединении.");
  }

  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const mimeType = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/mp4",
  ].find((candidate) => MediaRecorder.isTypeSupported(candidate));
  try {
    mediaRecorder = new MediaRecorder(
      stream,
      mimeType ? { mimeType, audioBitsPerSecond: 64_000 } : { audioBitsPerSecond: 64_000 },
    );
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    throw new Error("Не удалось запустить запись аудио.", { cause: error });
  }

  recordingStream = stream;
  recordingChunks = [];
  recordingAction = "cancel";
  recordingChatId = window.PulseChat.getActiveChatId();
  window.PulseChat?.notifyVoiceRecording?.(true);
  mediaRecorder.addEventListener("dataavailable", (event) => {
    if (event.data.size) recordingChunks.push(event.data);
    const totalSize = recordingChunks.reduce((total, chunk) => total + chunk.size, 0);
    if (totalSize > VOICE_LIMIT && mediaRecorder?.state === "recording") {
      recordingAction = "cancel";
      mediaRecorder.stop();
      showToast("Запись превысила допустимый размер 10 МБ.");
    }
  });
  mediaRecorder.addEventListener("stop", () => {
    const action = recordingAction;
    const type = (mediaRecorder?.mimeType || "audio/webm").split(";", 1)[0];
    const blob = new Blob(recordingChunks, { type });
    const durationSeconds = Math.max(0, (Date.now() - recordingStartedAt) / 1000);
    const chatId = recordingChatId;
    recordingChatId = null;
    const streamToStop = recordingStream;
    recordingStream = null;
    recordingChunks = [];
    mediaRecorder = null;
    streamToStop?.getTracks().forEach((track) => track.stop());
    finishRecordingUi();
    if (action === "send" && blob.size) {
      sendRecordedVoice(blob, type, chatId, durationSeconds).catch((error) => showToast(error.message));
    }
  });
  const composer = document.querySelector(".chat-composer");
  composer?.classList.add("is-recording");
  toolsRoot.querySelector("[data-media-recorder]").hidden = false;
  try {
    mediaRecorder.start(250);
    recordingStartedAt = Date.now();
  } catch (error) {
    mediaRecorder = null;
    recordingStream?.getTracks().forEach((track) => track.stop());
    recordingStream = null;
    recordingChatId = null;
    finishRecordingUi();
    throw new Error("Не удалось начать запись голосового сообщения.", { cause: error });
  }
  
  let lastVoicePing = Date.now();
  recordingInterval = window.setInterval(() => {
    toolsRoot.querySelector("[data-media-recording-time]").textContent =
      formatTimer(Date.now() - recordingStartedAt);
    if (Date.now() - lastVoicePing >= 2500) {
      lastVoicePing = Date.now();
      window.PulseChat?.notifyVoiceRecording?.(true);
    }
  }, 250);

}
function stopRecording(action) {
  if (!mediaRecorder || mediaRecorder.state !== "recording") return;
  window.PulseChat?.notifyVoiceRecording?.(false);
  recordingAction = action === "send" ? "send" : "cancel";
  mediaRecorder.stop();
}

function finishRecordingUi() {
  window.clearInterval(recordingInterval);
  recordingInterval = null;
  toolsRoot?.querySelector("[data-media-recorder]")?.setAttribute("hidden", "");
  const composer = document.querySelector(".chat-composer");
  composer?.classList.remove("is-recording");
  const timer = toolsRoot?.querySelector("[data-media-recording-time]");
  if (timer) timer.textContent = "00:00";
}

async function sendRecordedVoice(blob, type, chatId, durationSeconds) {
  if (blob.size > VOICE_LIMIT) {
    showToast("Размер голосового сообщения превышает 10 МБ.");
    return;
  }
  if (!chatId) {
    showToast("Выберите беседу перед отправкой голосового сообщения.");
    return;
  }
  const file = new File([blob], `voice-${Date.now()}`, { type });
  const uploaded = await uploadMediaFile(file, "voice");
  await window.PulseChat.sendMediaMessage(
    "voice",
    uploaded.media_url,
    "",
    chatId,
    { duration_seconds: durationSeconds },
  );
}

function attachDropZone(shell) {
  const overlay = createElement(
    "div",
    "media-drop-overlay",
    "Перетащите фото или видео сюда",
  );
  overlay.hidden = true;
  overlay.setAttribute("aria-hidden", "true");
  shell.append(overlay);
  let dragDepth = 0;

  shell.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    dragDepth += 1;
    shell.classList.add("media-chat-drop-active");
    overlay.hidden = false;
  });
  shell.addEventListener("dragover", (event) => {
    if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
  });
  shell.addEventListener("dragleave", (event) => {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      shell.classList.remove("media-chat-drop-active");
      overlay.hidden = true;
    }
  });
  shell.addEventListener("drop", (event) => {
    if (!event.dataTransfer?.files.length) return;
    event.preventDefault();
    dragDepth = 0;
    shell.classList.remove("media-chat-drop-active");
    overlay.hidden = true;
    const [file] = event.dataTransfer.files;
    showFilePreview(file);
  });
}

function installDropZone() {
  const shell = document.querySelector("[data-chat-shell]");
  if (shell) {
    attachDropZone(shell);
    return;
  }
  const observer = new MutationObserver(() => {
    const chatShell = document.querySelector("[data-chat-shell]");
    if (!chatShell) return;
    observer.disconnect();
    attachDropZone(chatShell);
  });
  observer.observe(document.body, { childList: true, subtree: true });
  window.setTimeout(() => observer.disconnect(), 15_000);
}

function handleDocumentClickOutside(event) {
  if (toolsRoot && !toolsRoot.contains(event.target)) closeStickerPopover();
}

function initialize() {
  if (!window.PulseCore || !document.querySelector('[data-slot="chat-input-tools"]')) return;
  try {
    buildTools();
    buildLightbox();
    buildStickerLightbox();
    installDropZone();
  } catch (error) {
    console.error("Media plugin initialization failed", error);
    showToast("Не удалось подключить инструменты медиа.");
    return;
  }
  document.addEventListener("click", handleDocumentClick);
  document.addEventListener("click", handleDocumentClickOutside);
  document.addEventListener("keydown", handleDocumentKeydown);
  document.addEventListener("pointerdown", handleSeekPointerDown);
  document.addEventListener("pointermove", handleSeekPointerMove);
  document.addEventListener("pointerup", handleSeekPointerEnd);
  document.addEventListener("pointercancel", handleSeekPointerEnd);
  for (const eventName of ["play", "pause", "ended", "error", "timeupdate", "loadedmetadata", "durationchange", "seeked"]) {
    document.addEventListener(eventName, handleAudioEvent, true);
  }
  window.PulseMedia = { openLightbox, closeLightbox };
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initialize, { once: true });
} else {
  initialize();
}
