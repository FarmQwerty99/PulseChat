const TOKEN_KEY = "pulsechat_access_token";
const USERNAME_PATTERN = /^[a-z0-9_]{3,24}$/;

let currentUser = null;
let authDialog = null;
let authGateOpen = false;
let registrationDraft = null;
let activePreviewUrl = null;

function readToken() {
  return localStorage.getItem(TOKEN_KEY) || sessionStorage.getItem(TOKEN_KEY);
}

function saveToken(token, rememberMe) {
  localStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(TOKEN_KEY);
  (rememberMe ? localStorage : sessionStorage).setItem(TOKEN_KEY, token);
}

function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(TOKEN_KEY);
  currentUser = null;
}

function errorText(error) {
  if (typeof error?.message === "string") return error.message;
  return "Не удалось выполнить запрос. Попробуйте ещё раз.";
}

function setFormError(form, error) {
  const target = form?.querySelector("[data-auth-error]");
  if (target) target.textContent = errorText(error);
  else window.PulseCore.showToast({ message: errorText(error), type: "error" });
}

async function request(path, { method = "GET", body, headers = {} } = {}) {
  const requestHeaders = new Headers(headers);
  const token = readToken();
  if (token) requestHeaders.set("Authorization", `Bearer ${token}`);
  const options = { method, headers: requestHeaders };
  if (body !== undefined) {
    if (body instanceof FormData) {
      options.body = body;
    } else {
      requestHeaders.set("Content-Type", "application/json");
      options.body = JSON.stringify(body);
    }
  }
  const response = await window.PulseCore.apiFetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail;
    const message =
      typeof detail === "string"
        ? detail
        : detail?.message || payload.message || `Ошибка запроса (${response.status})`;
    throw new Error(message);
  }
  return payload;
}

function mountModal(markup, { gate = authGateOpen, maxWidth = "480px" } = {}) {
  if (!window.PulseCore) return null;
  authGateOpen = gate;
  authDialog = window.PulseCore.openModal(markup, { maxWidth });
  if (gate) {
    const overlay = authDialog.closest(".modal-overlay");
    overlay.classList.add("auth-gate-overlay");
    overlay.addEventListener(
      "click",
      (event) => {
        if (event.target === overlay) event.stopImmediatePropagation();
      },
      true,
    );
  }
  return authDialog;
}

document.addEventListener(
  "keydown",
  (event) => {
    if (authGateOpen && event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  },
  true,
);

function loginMarkup() {
  return `
    <div class="auth-modal">
      <div class="auth-brand"><span class="auth-brand-mark">P</span><span>Pulse<span>Chat</span></span></div>
      <p class="auth-eyebrow">ВАШЕ РАБОЧЕЕ ПРОСТРАНСТВО</p>
      <h2 class="auth-heading">С возвращением</h2>
      <p class="auth-subheading">Войдите, чтобы продолжить общение.</p>
      <div class="auth-tabs" role="tablist">
        <button class="auth-tab is-active" type="button" data-auth-tab="login">Вход</button>
        <button class="auth-tab" type="button" data-auth-tab="register">Регистрация</button>
      </div>
      <form class="auth-form" data-login-form>
        <label class="auth-field">Email или @никнейм
          <input name="login" autocomplete="username" required placeholder="name@example.com или @username">
        </label>
        <label class="auth-field">Пароль
          <input name="password" type="password" autocomplete="current-password" required minlength="6" placeholder="Не менее 6 символов">
        </label>
        <div class="auth-form-row">
          <label class="auth-check"><input name="remember_me" type="checkbox" checked><span>Запомнить меня</span></label>
          <button class="auth-link" type="button" data-forgot>Забыли пароль?</button>
        </div>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Войти в аккаунт <span>↗</span></button>
      </form>
      <p class="auth-legal">Продолжая, вы соглашаетесь с правилами безопасного использования PulseChat.</p>
    </div>`;
}

function registrationStartMarkup() {
  return `
    <div class="auth-modal">
      <div class="auth-brand"><span class="auth-brand-mark">P</span><span>Pulse<span>Chat</span></span></div>
      <p class="auth-eyebrow">НОВОЕ РАБОЧЕЕ ПРОСТРАНСТВО</p>
      <h2 class="auth-heading">Создайте аккаунт</h2>
      <p class="auth-subheading">Шаг 1 из 2 · данные профиля</p>
      <div class="auth-tabs" role="tablist">
        <button class="auth-tab" type="button" data-auth-tab="login">Вход</button>
        <button class="auth-tab is-active" type="button" data-auth-tab="register">Регистрация</button>
      </div>
      <form class="auth-form" data-register-form>
        <label class="auth-field">Email
          <input name="email" type="email" autocomplete="email" required placeholder="name@example.com">
        </label>
        <label class="auth-field">Имя пользователя
          <div class="auth-username"><span>@</span><input name="username" autocomplete="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]{3,24}" placeholder="username"></div>
        </label>
        <label class="auth-field">Отображаемое имя
          <input name="display_name" autocomplete="name" required minlength="1" maxlength="40" placeholder="Как к вам обращаться">
        </label>
        <label class="auth-field">Пароль
          <input name="password" type="password" autocomplete="new-password" required minlength="6" maxlength="128" placeholder="Не менее 6 символов">
        </label>
        <label class="auth-field">Повторите пароль
          <input name="password_repeat" type="password" autocomplete="new-password" required minlength="6" maxlength="128" placeholder="Введите пароль ещё раз">
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Продолжить <span>→</span></button>
      </form>
    </div>`;
}

function registrationCodeMarkup(email) {
  return `
    <div class="auth-modal">
      <button class="auth-back" type="button" data-register-back>← Назад</button>
      <p class="auth-eyebrow">ПРОВЕРЬТЕ ПОЧТУ</p>
      <h2 class="auth-heading">Введите код</h2>
      <p class="auth-subheading">Мы отправили шестизначный код на <strong data-register-email></strong>. Код действует 10 минут.</p>
      <div class="auth-dev-code" data-dev-code hidden></div>
      <form class="auth-form" data-register-confirm>
        <label class="auth-field">Код подтверждения
          <input class="auth-code-input" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="000000">
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Подтвердить и создать аккаунт <span>↗</span></button>
      </form>
    </div>`;
}

function forgotMarkup(step = "request") {
  const confirmStep = step === "confirm";
  return `
    <div class="auth-modal">
      <button class="auth-back" type="button" data-back-login>← Ко входу</button>
      <p class="auth-eyebrow">БЕЗОПАСНОСТЬ АККАУНТА</p>
      <h2 class="auth-heading">Восстановление пароля</h2>
      <p class="auth-subheading">${confirmStep ? "Введите код из письма и новый пароль." : "Отправим код подтверждения на email аккаунта."}</p>
      <div class="auth-dev-code" data-dev-code hidden></div>
      <form class="auth-form" data-forgot-form data-step="${step}">
        <label class="auth-field">Email
          <input name="email" type="email" autocomplete="email" required placeholder="name@example.com" ${confirmStep ? "readonly" : ""}>
        </label>
        ${confirmStep ? `
          <label class="auth-field">Код подтверждения
            <input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="000000">
          </label>
          <label class="auth-field">Новый пароль
            <input name="new_password" type="password" autocomplete="new-password" required minlength="6" maxlength="128">
          </label>` : ""}
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">${confirmStep ? "Сохранить новый пароль" : "Отправить код"} <span>↗</span></button>
      </form>
    </div>`;
}

function bindTabs(dialog) {
  dialog.querySelectorAll("[data-auth-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      if (tab.dataset.authTab === "register") showRegistrationStart();
      else showLogin(authGateOpen);
    });
  });
}

function showLogin(gate = false) {
  const dialog = mountModal(loginMarkup(), { gate });
  bindTabs(dialog);
  dialog.querySelector("[data-forgot]").addEventListener("click", () => showForgotRequest());
  dialog.querySelector("[data-login-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    const rememberMe = form.elements.remember_me.checked;
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      const result = await request("/api/auth/login", {
        method: "POST",
        body: {
          login: values.login,
          password: values.password,
          remember_me: rememberMe,
        },
      });
      acceptSession(result, rememberMe);
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
  return dialog;
}

function showRegistrationStart() {
  const dialog = mountModal(registrationStartMarkup(), { gate: authGateOpen });
  bindTabs(dialog);
  dialog.querySelector("[data-register-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    if (values.password !== values.password_repeat) {
      setFormError(form, new Error("Пароли не совпадают."));
      return;
    }
    if (!USERNAME_PATTERN.test(values.username.toLowerCase())) {
      setFormError(form, new Error("Используйте 3–24 латинских символа, цифры или _."));
      return;
    }
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      const draft = {
        email: values.email,
        username: values.username.toLowerCase(),
        display_name: values.display_name,
        password: values.password,
      };
      const result = await request("/api/auth/register/request-code", {
        method: "POST",
        body: draft,
      });
      registrationDraft = draft;
      showRegistrationCode(result);
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
}

function showRegistrationCode(result = {}) {
  if (!registrationDraft) return showRegistrationStart();
  const dialog = mountModal(registrationCodeMarkup(), { gate: authGateOpen });
  dialog.querySelector("[data-register-email]").textContent = registrationDraft.email;
  dialog.querySelector("[data-register-back]").addEventListener("click", showRegistrationStart);
  const devCode = dialog.querySelector("[data-dev-code]");
  if (result.dev_code) {
    devCode.hidden = false;
    devCode.textContent = `Локальный код для разработки: ${result.dev_code}`;
    dialog.querySelector("[name=code]").value = result.dev_code;
  }
  dialog.querySelector("[data-register-confirm]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      const response = await request("/api/auth/register/confirm", {
        method: "POST",
        body: { ...registrationDraft, code: form.elements.code.value },
      });
      registrationDraft = null;
      acceptSession(response, true);
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
}

function showForgotRequest() {
  const dialog = mountModal(forgotMarkup(), { gate: authGateOpen });
  dialog.querySelector("[data-back-login]").addEventListener("click", () => showLogin(authGateOpen));
  dialog.querySelector("[data-forgot-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      const email = form.elements.email.value.trim();
      const result = await request("/api/auth/password/request-code", {
        method: "POST",
        body: { email },
      });
      showForgotConfirm(email, result);
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
}

function showForgotConfirm(email, result = {}) {
  const dialog = mountModal(forgotMarkup("confirm"), { gate: authGateOpen });
  const form = dialog.querySelector("[data-forgot-form]");
  form.elements.email.value = email;
  dialog.querySelector("[data-back-login]").addEventListener("click", () => showLogin(authGateOpen));
  const devCode = dialog.querySelector("[data-dev-code]");
  if (result.dev_code) {
    devCode.hidden = false;
    devCode.textContent = `Локальный код для разработки: ${result.dev_code}`;
    form.elements.code.value = result.dev_code;
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      await request("/api/auth/password/confirm", {
        method: "POST",
        body: {
          email: form.elements.email.value,
          code: form.elements.code.value,
          new_password: form.elements.new_password.value,
        },
      });
      window.PulseCore.showToast({
        message: "Пароль обновлён. Теперь войдите с новым паролем.",
        type: "success",
      });
      showLogin(authGateOpen);
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
}

function acceptSession(response, rememberMe) {
  saveToken(response.access_token, rememberMe);
  currentUser = response.user;
  authGateOpen = false;
  window.PulseCore.closeModal();
  renderProfileButton();
  window.PulseCore.showToast({
    message: `Добро пожаловать, ${currentUser.display_name}!`,
    type: "success",
  });
}

function initials(displayName) {
  return String(displayName || "PC")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0] || "")
    .join("")
    .toUpperCase();
}

function renderProfileButton() {
  const button = document.querySelector(".profile-button");
  if (!button) return;
  button.classList.toggle("is-authenticated", Boolean(currentUser));
  button.replaceChildren();
  if (!currentUser) {
    button.textContent = "Войти";
    button.setAttribute("aria-label", "Войти или создать аккаунт");
    button.onclick = () => showLogin(false);
    return;
  }
  const avatar = document.createElement("span");
  avatar.className = "auth-header-avatar";
  avatar.textContent = initials(currentUser.display_name);
  if (currentUser.avatar_url) {
    const image = document.createElement("img");
    image.src = currentUser.avatar_url;
    image.alt = "";
    image.addEventListener("error", () => image.remove(), { once: true });
    avatar.replaceChildren(image);
  }
  const meta = document.createElement("span");
  meta.className = "auth-header-meta";
  const name = document.createElement("strong");
  name.textContent = currentUser.display_name;
  const username = document.createElement("small");
  username.textContent = `@${currentUser.username}`;
  meta.append(name, username);
  button.append(avatar, meta);
  button.setAttribute("aria-label", `Профиль ${currentUser.display_name}`);
  button.onclick = () => openProfile();
}

function profileMarkup() {
  return `
    <div class="auth-modal auth-profile">
      <p class="auth-eyebrow">АККАУНТ PULSECHAT</p>
      <h2 class="auth-heading">Настройки профиля</h2>
      <div class="auth-profile-tabs">
        <button type="button" class="auth-profile-tab is-active" data-profile-tab="profile">Профиль</button>
        <button type="button" class="auth-profile-tab" data-profile-tab="about">О платформе</button>
        <button type="button" class="auth-profile-tab" data-profile-tab="security">Безопасность</button>
      </div>
      <div class="auth-profile-identity">
        <div class="auth-avatar-preview" data-avatar-preview></div>
        <div><strong data-user-display></strong><span data-user-handle></span><small>ID <b data-user-public-id></b></small></div>
        <label class="auth-avatar-upload" title="Изменить аватар">Изменить фото
          <input type="file" accept="image/jpeg,image/png,image/webp" data-avatar-file hidden>
        </label>
      </div>
      <form class="auth-form auth-profile-form" data-profile-form>
        <label class="auth-field">Отображаемое имя
          <input name="display_name" required minlength="1" maxlength="40">
        </label>
        <label class="auth-field">Имя пользователя
          <div class="auth-username"><span>@</span><input name="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]{3,24}"></div>
        </label>
        <label class="auth-field">О себе
          <textarea name="bio" maxlength="500" rows="3" placeholder="Расскажите немного о себе"></textarea>
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Сохранить изменения <span>↗</span></button>
      </form>
      <div class="auth-profile-extra" data-profile-extra></div>
      <div class="auth-profile-footer">
        <span>Защищённое пространство PulseChat</span>
        <button type="button" class="auth-logout" data-logout>Выйти из аккаунта</button>
      </div>
    </div>`;
}

function aboutMarkup() {
  return `
    <div class="auth-info-panel">
      <div class="auth-info-mark">✦</div>
      <p class="auth-eyebrow">PULSECHAT ENTERPRISE</p>
      <h3>Общение, созданное вокруг вас.</h3>
      <p>PulseChat — модульная платформа. Чаты, группы, каналы и инструменты подключаются независимо, а ядро продолжает работать при сбое отдельного модуля.</p>
      <div class="auth-version-row"><span>Версия ядра</span><strong data-kernel-version></strong></div>
      <div class="auth-policy">
        <strong>Правила использования</strong>
        <p>Уважайте других участников, не публикуйте незаконный контент и не пытайтесь получить доступ к чужим аккаунтам. Данные профиля используются для работы мессенджера и защиты аккаунта.</p>
      </div>
    </div>`;
}

function securityMarkup() {
  return `
    <div class="auth-security-panel">
      <p class="auth-eyebrow">ЗАЩИТА АККАУНТА</p>
      <h3>Смена пароля</h3>
      <p>Мы отправим одноразовый код на ваш подтверждённый email.</p>
      <div class="auth-dev-code" data-security-dev-code hidden></div>
      <form class="auth-form" data-security-form>
        <label class="auth-field">Код из письма
          <div class="auth-code-row"><input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" placeholder="000000" required><button type="button" class="auth-secondary-button" data-request-password-code>Получить код</button></div>
        </label>
        <label class="auth-field">Новый пароль
          <input name="new_password" type="password" autocomplete="new-password" minlength="6" maxlength="128" required>
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Обновить пароль <span>↗</span></button>
      </form>
    </div>`;
}

function openProfile(tab = "profile") {
  if (!currentUser) return showLogin(false);
  const dialog = mountModal(profileMarkup(), { gate: false, maxWidth: "680px" });
  const profileForm = dialog.querySelector("[data-profile-form]");
  const extra = dialog.querySelector("[data-profile-extra]");
  dialog.querySelector("[data-user-display]").textContent = currentUser.display_name;
  dialog.querySelector("[data-user-handle]").textContent = `@${currentUser.username}`;
  dialog.querySelector("[data-user-public-id]").textContent = `#${currentUser.public_id}`;
  profileForm.elements.display_name.value = currentUser.display_name;
  profileForm.elements.username.value = currentUser.username;
  profileForm.elements.bio.value = currentUser.bio || "";
  renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), currentUser.avatar_url);

  dialog.querySelectorAll("[data-profile-tab]").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.profileTab === tab);
    button.addEventListener("click", () => openProfile(button.dataset.profileTab));
  });
  dialog.querySelector("[data-logout]").addEventListener("click", logout);
  profileForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector(".auth-submit");
    button.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      const response = await request("/api/auth/profile", {
        method: "PATCH",
        body: {
          display_name: data.display_name,
          username: data.username,
          bio: data.bio || null,
        },
      });
      currentUser = response;
      renderProfileButton();
      window.PulseCore.showToast({ message: "Профиль сохранён.", type: "success" });
      openProfile("profile");
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
    }
  });
  dialog.querySelector("[data-avatar-file]").addEventListener("change", async (event) => {
    const file = event.currentTarget.files?.[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      window.PulseCore.showToast({ message: "Размер аватара не должен превышать 5 МБ.", type: "error" });
      event.currentTarget.value = "";
      return;
    }
    if (activePreviewUrl) URL.revokeObjectURL(activePreviewUrl);
    activePreviewUrl = URL.createObjectURL(file);
    renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), activePreviewUrl);
    const body = new FormData();
    body.append("file", file);
    try {
      const response = await request("/api/auth/avatar", { method: "POST", body });
      currentUser = response;
      renderProfileButton();
      openProfile("profile");
      window.PulseCore.showToast({ message: "Аватар обновлён.", type: "success" });
    } catch (error) {
      window.PulseCore.showToast({ message: errorText(error), type: "error" });
      renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), currentUser.avatar_url);
    }
  });

  if (tab === "about") {
    extra.innerHTML = aboutMarkup();
    extra.querySelector("[data-kernel-version]").textContent =
      document.querySelector("#app-version")?.textContent || "2.0.0";
  } else if (tab === "security") {
    extra.innerHTML = securityMarkup();
    bindSecurityForm(extra);
  } else {
    extra.replaceChildren();
  }
}

function renderAvatarPreview(container, source) {
  container.replaceChildren();
  if (source) {
    const image = document.createElement("img");
    image.src = source;
    image.alt = "Аватар профиля";
    image.addEventListener("error", () => image.remove(), { once: true });
    container.append(image);
  } else {
    container.textContent = initials(currentUser?.display_name);
  }
}

function bindSecurityForm(container) {
  const form = container.querySelector("[data-security-form]");
  container.querySelector("[data-request-password-code]").addEventListener("click", async () => {
    try {
      const result = await request("/api/auth/password/request-code", {
        method: "POST",
        body: {},
      });
      const devCode = container.querySelector("[data-security-dev-code]");
      if (result.dev_code) {
        devCode.hidden = false;
        devCode.textContent = `Локальный код для разработки: ${result.dev_code}`;
        form.elements.code.value = result.dev_code;
      }
      window.PulseCore.showToast({ message: result.message, type: "info" });
    } catch (error) {
      setFormError(form, error);
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await request("/api/auth/password/confirm", {
        method: "POST",
        body: {
          code: form.elements.code.value,
          new_password: form.elements.new_password.value,
        },
      });
      window.PulseCore.showToast({ message: "Пароль обновлён.", type: "success" });
      form.reset();
    } catch (error) {
      setFormError(form, error);
    }
  });
}

async function logout() {
  if (!window.confirm("Выйти из аккаунта PulseChat?")) return;
  try {
    await request("/api/auth/logout", { method: "POST" });
  } catch (error) {
    window.PulseCore.showToast({ message: errorText(error), type: "warning" });
  } finally {
    clearToken();
    authGateOpen = false;
    window.PulseCore.closeModal();
    renderProfileButton();
    showLogin(true);
  }
}

async function initializeAuth() {
  renderProfileButton();
  const token = readToken();
  if (token) {
    try {
      currentUser = await request("/api/auth/me");
      renderProfileButton();
      return;
    } catch {
      clearToken();
    }
  }
  showLogin(true);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeAuth, { once: true });
} else {
  initializeAuth();
}
