const STATUS_URL = "/api/system/status";
const POLL_INTERVAL = 15_000;
const UNSAFE_HTML_ELEMENTS = new Set([
  "BASE",
  "EMBED",
  "IFRAME",
  "LINK",
  "MATH",
  "META",
  "OBJECT",
  "SCRIPT",
  "STYLE",
  "SVG",
]);
const VALID_TOAST_TYPES = new Set(["info", "success", "warning", "error"]);
const URL_ATTRIBUTES = new Set(["action", "formaction", "href", "poster", "src", "xlink:href"]);

function sanitizeFragment(fragment) {
  const nodes = [...fragment.childNodes];
  for (const node of nodes) {
    if (node.nodeType !== Node.ELEMENT_NODE) continue;
    const element = node;
    if (UNSAFE_HTML_ELEMENTS.has(element.tagName)) {
      element.remove();
      continue;
    }
    for (const attribute of [...element.attributes]) {
      const name = attribute.name.toLowerCase();
      const value = attribute.value.trim();
      if (name.startsWith("on") || name === "srcdoc" || name === "style") {
        element.removeAttribute(attribute.name);
      } else if (URL_ATTRIBUTES.has(name)) {
        try {
          const parsed = new URL(value, window.location.href);
          const safeProtocol =
            parsed.protocol === "http:" ||
            parsed.protocol === "https:" ||
            (name === "href" && ["mailto:", "tel:"].includes(parsed.protocol));
          const safeFormTarget =
            !["action", "formaction"].includes(name) ||
            parsed.origin === window.location.origin;
          if (!safeProtocol || !safeFormTarget) element.removeAttribute(attribute.name);
          else if (name === "href" && parsed.origin !== window.location.origin) {
            element.setAttribute("rel", "noopener noreferrer");
          }
        } catch {
          element.removeAttribute(attribute.name);
        }
      }
    }
    sanitizeFragment(element);
  }
  return fragment;
}

class SystemKernelClient {
  constructor() {
    this.version = null;
    this.bannerBar = document.querySelector("#degradation-banners");
    this.toastRegion = document.querySelector("#toast-region");
    this.modalRoot = document.querySelector("#modals-root");
    this.pollTimer = null;
    this.pluginBanners = new Map();
    this.updateBanner = null;
    this.loadedAssets = new Map();
    this.modalOverlay = null;
    this.modalPreviousFocus = null;
    this.slotOrder = 0;
    this.buttonBusyStates = new WeakMap();
    this.currentClickButton = null;
    document.addEventListener("click", this.handleButtonClick, true);
    document.addEventListener("submit", this.handleFormSubmit, true);
  }

  async start() {
    await this.refreshStatus();
    this.pollTimer = window.setInterval(() => {
      this.refreshStatus().catch((error) => console.error("System status polling failed", error));
    }, POLL_INTERVAL);
  }

  async refreshStatus() {
    const response = await this.apiFetch(STATUS_URL, {
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error(`System status returned ${response.status}`);
    const status = await response.json();
    this.renderStatus(status);
    await this.loadPluginAssets(status);
  }

renderStatus(status) {
    const currentVersion = String(status.app_version ?? "unknown");
    document.querySelector("#app-version").textContent = currentVersion;

    const isProd = status.env === "production";
    const dbName = status.database_backend === "postgresql" ? "PostgreSQL" : "SQLite";
    const cacheName = status.cache?.status === "online" ? "Redis" : "Memory";
    const storageOk = status.storage?.status === "online" || status.storage === "online";

    const topLabel = `${isProd ? "Production" : "Local"} • ${dbName} + ${cacheName}`;
    const labelEl = document.querySelector("#system-label");
    if (labelEl) {
      labelEl.textContent = topLabel;
      labelEl.title = `БД: ${status.database ?? dbName} | Кэш: ${status.cache?.status ?? cacheName} | Storage: ${storageOk ? "online" : "local"}`;
    }

    const sidebarStatusEl = document.querySelector("#sidebar-runtime-status");
    if (sidebarStatusEl) {
      sidebarStatusEl.textContent = isProd
        ? `${dbName} • ${cacheName}`
        : `Локальный стенд (${dbName})`;
    }

    if (this.version !== null && this.version !== currentVersion) this.showUpdateBanner();
    this.version = currentVersion;

    const plugins = status.plugins ?? {};
    for (const [name, plugin] of Object.entries(plugins)) {
      if (plugin.status === "offline" || plugin.status === "degraded") {
        this.showPluginBanner(name, plugin);
      } else {
        this.removePluginBanner(name);
      }
    }
    for (const name of this.pluginBanners.keys()) {
      if (!(name in plugins)) this.removePluginBanner(name);
    }
  }

  async loadPluginAssets(status) {
    const plugins = status.plugins ?? {};
    const loads = [];
    for (const [pluginName, plugin] of Object.entries(plugins)) {
      if (plugin.status === "offline" || !plugin.assets) continue;
      const assets = plugin.assets;
      const styles = Array.isArray(assets.css) ? assets.css : assets.css ? [assets.css] : [];
      const scripts = Array.isArray(assets.js) ? assets.js : assets.js ? [assets.js] : [];
      for (const url of styles) loads.push(this.loadAsset(pluginName, url, "css"));
      for (const url of scripts) loads.push(this.loadAsset(pluginName, url, "js"));
    }
    await Promise.all(loads);
  }

  async loadAsset(pluginName, assetUrl, type) {
    if (typeof assetUrl !== "string" || !assetUrl.trim()) return;
    let url;
    try {
      url = new URL(assetUrl, window.location.href);
      if (!["http:", "https:"].includes(url.protocol)) throw new Error("Unsupported asset URL protocol");
      if (url.origin !== window.location.origin) throw new Error("Plugin assets must use the current origin");
    } catch (error) {
      console.error(`Invalid ${type} asset URL for plugin ${pluginName}`, error);
      return;
    }

    const key = `${type}:${url.href}`;
    if (this.loadedAssets.has(key)) return this.loadedAssets.get(key);
    const promise = (async () => {
      if (type === "css") {
        await new Promise((resolve, reject) => {
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.href = url.href;
          link.dataset.pluginAsset = pluginName;
          link.onload = resolve;
          link.onerror = () => {
            link.remove();
            reject(new Error(`Unable to load stylesheet ${url.href}`));
          };
          document.head.append(link);
        });
      } else if (type === "js") {
        await import(url.href);
      } else {
        throw new Error(`Unsupported plugin asset type: ${type}`);
      }
    })().catch((error) => {
      console.error(`Unable to load ${type} asset for plugin ${pluginName}`, error);
    });
    this.loadedAssets.set(key, promise);
    return promise;
  }

  registerSlot(slotName, elementOrHtml, options = {}) {
    const slot = [...document.querySelectorAll("[data-slot]")].find(
      (candidate) => candidate.dataset.slot === slotName,
    );
    if (!slot) throw new Error(`Unknown PulseCore UI slot: ${slotName}`);
    const order = options.order ?? 100;
    if (!Number.isFinite(order)) throw new TypeError("Slot order must be a finite number");

    const wrapper = document.createElement("div");
    wrapper.dataset.slotItem = "";
    wrapper.dataset.order = String(order);
    wrapper.dataset.sequence = String(this.slotOrder++);
    if (typeof elementOrHtml === "string") {
      const template = document.createElement("template");
      template.innerHTML = elementOrHtml;
      wrapper.append(sanitizeFragment(template.content));
    } else if (elementOrHtml instanceof Node) {
      const content =
        elementOrHtml instanceof DocumentFragment ? elementOrHtml : elementOrHtml;
      wrapper.append(sanitizeFragment(content));
    } else {
      throw new TypeError("Slot content must be an HTML string, Node, or DocumentFragment");
    }

    const next = [...slot.querySelectorAll(":scope > [data-slot-item]")].find((item) => {
      const existingOrder = Number(item.dataset.order);
      const existingSequence = Number(item.dataset.sequence);
      return existingOrder > order || (existingOrder === order && existingSequence > this.slotOrder - 1);
    });
    slot.insertBefore(wrapper, next ?? null);
    if (slotName === "chat-list-container") slot.classList.add("has-plugin-items");
    let registered = true;
    return () => {
      if (!registered) return;
      registered = false;
      wrapper.remove();
      if (
        slotName === "chat-list-container" &&
        !slot.querySelector(":scope > [data-slot-item]")
      ) {
        slot.classList.remove("has-plugin-items");
      }
    };
  }

  showPluginBanner(name, plugin) {
    let banner = this.pluginBanners.get(name);
    if (!banner) {
      banner = this.createBanner();
      banner.classList.add("banner-warning");
      this.pluginBanners.set(name, banner);
    }
    const content = banner.querySelector(".banner-content");
    const title = document.createElement("div");
    title.className = "banner-title";
    const moduleTitle = plugin.title || name;
    title.textContent = `${moduleTitle}: модуль временно недоступен — часть функций приостановлена`;
    const detail = document.createElement("div");
    detail.className = "banner-detail";
    detail.hidden = true;
    detail.textContent = plugin.error_message || "Модуль работает в ограниченном режиме.";
    content.replaceChildren(title, detail);
    const toggle = banner.querySelector(".banner-toggle");
    toggle.hidden = !plugin.error_message;
    toggle.onclick = () => {
      detail.hidden = !detail.hidden;
      toggle.textContent = detail.hidden ? "Подробнее" : "Свернуть";
    };
    toggle.textContent = "Подробнее";
    banner.dataset.status = plugin.status;
  }

  removePluginBanner(name) {
    const banner = this.pluginBanners.get(name);
    if (!banner) return;
    this.dismissBanner(banner);
    this.pluginBanners.delete(name);
  }

  showUpdateBanner() {
    if (this.updateBanner) return;
    const banner = this.createBanner();
    banner.classList.add("banner-update");
    banner.querySelector(".banner-icon").textContent = "↻";
    banner.querySelector(".banner-title").textContent =
      "Доступно обновление платформы — нажмите, чтобы обновить";
    banner.querySelector(".banner-detail").remove();
    banner.querySelector(".banner-toggle").remove();
    banner.addEventListener("click", () => window.location.reload(), { once: true });
    this.updateBanner = banner;
  }

  createBanner() {
    const banner = document.createElement("div");
    banner.className = "banner is-entering";
    const icon = document.createElement("span");
    icon.className = "banner-icon";
    icon.textContent = "!";
    const content = document.createElement("div");
    content.className = "banner-content";
    const title = document.createElement("div");
    title.className = "banner-title";
    const detail = document.createElement("div");
    detail.className = "banner-detail";
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "banner-toggle";
    toggle.textContent = "Подробнее";
    const close = document.createElement("button");
    close.type = "button";
    close.className = "banner-close";
    close.setAttribute("aria-label", "Скрыть уведомление");
    close.textContent = "×";
    close.addEventListener("click", (event) => {
      event.stopPropagation();
      this.dismissBanner(banner);
    });
    content.append(title, detail);
    banner.append(icon, content, toggle, close);
    this.bannerBar.append(banner);
    requestAnimationFrame(() => banner.classList.remove("is-entering"));
    return banner;
  }

  dismissBanner(banner) {
    banner.classList.add("is-hidden");
    window.setTimeout(() => banner.remove(), 350);
  }

  toast(message, { duration = 5000 } = {}) {
    return this.showToast({ message: String(message), duration });
  }

  showToast({
    title = "",
    message = "",
    type = "info",
    duration = 8000,
    actions = [],
  } = {}) {
    const toast = document.createElement("div");
    const safeType = VALID_TOAST_TYPES.has(type) ? type : "info";
    toast.className = `toast toast-${safeType}`;
    const copy = document.createElement("div");
    copy.className = "toast-copy";
    if (title) {
      const heading = document.createElement("div");
      heading.className = "toast-title";
      heading.textContent = String(title);
      copy.append(heading);
    }
    const text = document.createElement("div");
    text.className = "toast-message";
    text.textContent = String(message);
    copy.append(text);

    if (Array.isArray(actions) && actions.length > 0) {
      const actionBar = document.createElement("div");
      actionBar.className = "toast-actions";
      for (const action of actions) {
        if (!action || typeof action.label !== "string" || typeof action.onClick !== "function") {
          console.warn("Ignoring malformed toast action", action);
          continue;
        }
        const button = document.createElement("button");
        button.type = "button";
        button.className = "toast-action";
        button.textContent = action.label;
        button.addEventListener("click", async () => {
          try {
            await action.onClick();
          } catch (error) {
            console.error("Toast action failed", error);
          }
        });
        actionBar.append(button);
      }
      if (actionBar.childElementCount > 0) copy.append(actionBar);
    }

    const close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Закрыть уведомление");
    close.textContent = "×";
    let timeout = null;
    const remove = () => {
      if (timeout !== null) window.clearTimeout(timeout);
      toast.remove();
    };
    close.addEventListener("click", remove, { once: true });
    toast.append(copy, close);
    if (Number.isFinite(duration) && duration > 0) {
      const progress = document.createElement("div");
      progress.className = "toast-progress";
      progress.style.animationDuration = `${duration}ms`;
      toast.append(progress);
      timeout = window.setTimeout(remove, duration);
    }
    this.toastRegion.append(toast);
    return remove;
  }

  openModal(htmlContent, { maxWidth = "720px" } = {}) {
    const content = document.createElement("div");
    content.className = "modal-content";
    if (typeof htmlContent === "string") {
      const template = document.createElement("template");
      template.innerHTML = htmlContent;
      content.append(sanitizeFragment(template.content));
    } else if (htmlContent instanceof Node) {
      content.append(sanitizeFragment(htmlContent));
    } else {
      throw new TypeError("Modal content must be an HTML string or Node");
    }

    const previousFocus = this.modalOverlay
      ? this.modalPreviousFocus
      : document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    if (this.modalOverlay) this.closeModal(false, true);
    this.lockModalBackground();
    this.modalPreviousFocus = previousFocus;
    const overlay = document.createElement("div");
    overlay.className = "modal-backdrop";
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) this.closeModal();
    });
    overlay.addEventListener(
      "wheel",
      (event) => {
        if (event.target === overlay) event.preventDefault();
      },
      { passive: false },
    );
    const dialog = document.createElement("section");
    dialog.className = "modal-dialog";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("tabindex", "-1");
    dialog.style.maxWidth = maxWidth;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "modal-close";
    close.setAttribute("aria-label", "Закрыть окно");
    close.textContent = "×";
    close.addEventListener("click", () => this.closeModal());
    dialog.append(close, content);
    overlay.append(dialog);
    this.modalRoot.append(overlay);
    this.modalOverlay = overlay;
    document.addEventListener("keydown", this.handleModalKeydown);
    dialog.focus();
    return dialog;
  }

  handleModalKeydown = (event) => {
    if (event.key === "Escape") this.closeModal();
  };

  lockModalBackground() {
    document.body.classList.add("modal-open");
    document.querySelector(".app-shell")?.setAttribute("inert", "");
  }

  unlockModalBackground() {
    document.body.classList.remove("modal-open");
    document.querySelector(".app-shell")?.removeAttribute("inert");
  }

  closeModal(restoreFocus = true, preserveBackgroundLock = false) {
    if (!this.modalOverlay) {
      if (!preserveBackgroundLock) this.unlockModalBackground();
      return;
    }
    const overlay = this.modalOverlay;
    this.modalOverlay = null;
    overlay.classList.add("is-closing");
    document.removeEventListener("keydown", this.handleModalKeydown);
    if (!preserveBackgroundLock) this.unlockModalBackground();
    if (restoreFocus && this.modalPreviousFocus?.isConnected) this.modalPreviousFocus.focus();
    this.modalPreviousFocus = null;
    window.setTimeout(() => overlay.remove(), 220);
  }

async apiFetch(input, init = {}) {
    const activeElement = document.activeElement;
    const button =
      this.currentClickButton instanceof HTMLButtonElement &&
      this.isMutationButton(this.currentClickButton)
        ? this.currentClickButton
        : activeElement instanceof HTMLButtonElement && this.isMutationButton(activeElement)
          ? activeElement
          : null;
    if (button) this.beginButtonRequest(button);
    try {
      const response = await fetch(input, init);
      const url = typeof input === "string" ? input : input?.url || "";
      if (response.status === 401 && !url.includes("/api/auth/login") && !url.includes("/api/auth/register")) {
        localStorage.removeItem("pulse_token");
        localStorage.removeItem("access_token");
        window.dispatchEvent(new CustomEvent("pulse:unauthorized"));
      } else if (response.status === 503) {
        let payload = {};
        try {
          payload = await response.clone().json();
        } catch {
          payload = {};
        }
        this.showToast({
          title: payload.title || payload.plugin || "Сервис недоступен",
          message: payload.message || "Сервис временно недоступен.",
          type: "warning",
        });
      }
      return response;
    } finally {
      if (button) this.endButtonRequest(button);
    }
  }

  handleButtonClick = (event) => {
    const target = event.target;
    const button = target instanceof Element ? target.closest("button") : null;
    if (!button || !this.isMutationButton(button)) return;
    if (button.dataset.busy === "true") {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    this.setClickButton(button);
  };

  handleFormSubmit = (event) => {
    const button = event.submitter;
    if (!(button instanceof HTMLButtonElement) || !this.isMutationButton(button)) return;
    if (button.dataset.busy === "true") {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    this.setClickButton(button);
  };

  isMutationButton(button) {
    if (button.matches(".tab-btn, [data-tab]")) return false;
    return button.matches("[data-network-mutation]") ||
      (button.form !== null && button.type === "submit");
  }

  setClickButton(button) {
    this.currentClickButton = button;
    window.setTimeout(() => {
      if (this.currentClickButton === button) this.currentClickButton = null;
    }, 0);
  }

  setButtonBusy(button) {
    if (this.buttonBusyStates.has(button)) return;
    const state = {
      pendingRequests: 0,
      wasDisabled: button.disabled,
      spinner: document.createElement("span"),
    };
    state.spinner.className = "button-spinner";
    state.spinner.setAttribute("aria-hidden", "true");
    button.dataset.busy = "true";
    button.setAttribute("aria-busy", "true");
    button.disabled = true;
    button.append(state.spinner);
    this.buttonBusyStates.set(button, state);
  }

  beginButtonRequest(button) {
    this.setButtonBusy(button);
    const state = this.buttonBusyStates.get(button);
    if (state) state.pendingRequests += 1;
  }

  endButtonRequest(button) {
    const state = this.buttonBusyStates.get(button);
    if (!state) return;
    state.pendingRequests = Math.max(0, state.pendingRequests - 1);
    this.releaseButtonIfIdle(button, state);
  }

  releaseButtonIfIdle(button, state) {
    if (state.pendingRequests > 0) return;
    button.removeAttribute("data-busy");
    button.removeAttribute("aria-busy");
    button.disabled = state.wasDisabled;
    state.spinner.remove();
    this.buttonBusyStates.delete(button);
  }

  connectWebSocket(path, { onOpen, onMessage, onClose, onError } = {}) {
    let socket = null;
    let reconnectTimer = null;
    let reconnectAttempt = 0;
    let manuallyClosed = false;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = new URL(path, `${protocol}//${window.location.host}`);

    const connect = () => {
      if (manuallyClosed) return;
      socket = new WebSocket(url);
      socket.addEventListener("open", (event) => {
        reconnectAttempt = 0;
        onOpen?.(event);
      });
      socket.addEventListener("message", (event) => onMessage?.(event));
      socket.addEventListener("error", (event) => onError?.(event));
      socket.addEventListener("close", (event) => {
        onClose?.(event);
        if (manuallyClosed) return;
        const delay = Math.min(1000 * 2 ** reconnectAttempt, 30_000);
        reconnectAttempt += 1;
        reconnectTimer = window.setTimeout(connect, delay + Math.random() * 400);
      });
    };
    connect();
    return {
      send(data) {
        if (!socket || socket.readyState !== WebSocket.OPEN) return false;
        socket.send(typeof data === "string" ? data : JSON.stringify(data));
        return true;
      },
      close() {
        manuallyClosed = true;
        window.clearTimeout(reconnectTimer);
        socket?.close();
      },
      get readyState() {
        return socket?.readyState ?? WebSocket.CLOSED;
      },
    };
  }
}

const kernel = new SystemKernelClient();
window.PulseCore = {
  registerSlot: (slotName, elementOrHtml, options) =>
    kernel.registerSlot(slotName, elementOrHtml, options),
  showToast: (options) => kernel.showToast(options),
  toast: (message, options) => kernel.toast(message, options),
  openModal: (htmlContent, options) => kernel.openModal(htmlContent, options),
  closeModal: () => kernel.closeModal(),
  loadPluginAssets: () => kernel.refreshStatus(),
  apiFetch: (input, init) => kernel.apiFetch(input, init),
  connectWebSocket: (path, handlers) => kernel.connectWebSocket(path, handlers),
  refreshStatus: () => kernel.refreshStatus(),
};

document.addEventListener("DOMContentLoaded", () => {
  kernel.start().catch((error) => {
    console.error("Initial system status request failed", error);
    document.querySelector("#system-label").textContent = "Не удалось получить статус";
  });
  document.querySelectorAll("[data-toast]").forEach((button) => {
    button.addEventListener("click", () => kernel.toast(button.dataset.toast));
  });
});
