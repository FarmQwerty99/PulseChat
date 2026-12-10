const TOKEN_KEY = "pulsechat_access_token";
const USERNAME_PATTERN = /^[a-z0-9_]{3,24}$/;

let currentUser = null;
let authDialog = null;
let profileDialog = null;
let authGateOpen = false;
let registrationDraft = null;
let activePreviewUrl = null;
let authStateReady = false;

window.PulseAuth = {
  getState: () => ({
    ready: authStateReady,
    token: readToken(),
    user: currentUser
      ? { id: currentUser.id, global_role: currentUser.global_role }
      : null,
  }),
};

function publishAuthState() {
  authStateReady = true;
  document.dispatchEvent(new CustomEvent("pulsechat:auth-state"));
}

function readToken() {
  try {
    const token = localStorage.getItem(TOKEN_KEY);
    if (token) return token;
  } catch {
    // Continue with the tab-scoped session store when local storage is unavailable.
  }
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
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

function loginMarkup() {
  return `
    <section class="auth-panel is-active" data-auth-view="login">
      <div class="auth-brand"><span class="auth-brand-mark">P</span><span>Pulse<span>Chat</span></span></div>
      <p class="auth-eyebrow">PULSECHAT</p>
      <h2 class="auth-heading">С возвращением</h2>
      <p class="auth-subheading">Войдите, чтобы продолжить общение.</p>
      <div class="auth-tabs" role="tablist">
        <button class="auth-tab is-active" type="button" data-auth-tab="login" aria-selected="true">Вход</button>
        <button class="auth-tab" type="button" data-auth-tab="register" aria-selected="false">Регистрация</button>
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
    </section>`;
}

function registrationStartMarkup() {
  return `
    <section class="auth-panel" data-auth-view="register" hidden>
      <div class="auth-brand"><span class="auth-brand-mark">P</span><span>Pulse<span>Chat</span></span></div>
      <p class="auth-eyebrow">НАЧНИТЕ ОБЩАТЬСЯ</p>
      <h2 class="auth-heading">Создайте аккаунт</h2>
      <p class="auth-subheading">Шаг 1 из 2 · данные профиля</p>
      <div class="auth-tabs" role="tablist">
        <button class="auth-tab" type="button" data-auth-tab="login" aria-selected="false">Вход</button>
        <button class="auth-tab is-active" type="button" data-auth-tab="register" aria-selected="true">Регистрация</button>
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
    </section>`;
}

function registrationCodeMarkup() {
  return `
    <section class="auth-panel" data-auth-view="register-code" hidden>
      <button class="auth-back" type="button" data-register-back>← Назад</button>
      <p class="auth-eyebrow">ПРОВЕРЬТЕ ПОЧТУ</p>
      <h2 class="auth-heading">Введите код</h2>
      <p class="auth-subheading">Мы отправили шестизначный код на <strong data-register-email></strong>. Код действует 10 минут.</p>
      <div class="auth-dev-code" data-register-dev-code hidden></div>
      <form class="auth-form" data-register-confirm>
        <label class="auth-field">Код подтверждения
          <input class="auth-code-input" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="000000">
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Подтвердить и создать аккаунт <span>↗</span></button>
      </form>
    </section>`;
}

function forgotMarkup() {
  return `
    <section class="auth-panel" data-auth-view="forgot-request" hidden>
      <button class="auth-back" type="button" data-back-login>← Ко входу</button>
      <p class="auth-eyebrow">БЕЗОПАСНОСТЬ АККАУНТА</p>
      <h2 class="auth-heading">Восстановление пароля</h2>
      <p class="auth-subheading">Отправим код подтверждения на email аккаунта.</p>
      <form class="auth-form" data-forgot-request-form>
        <label class="auth-field">Email
          <input name="email" type="email" autocomplete="email" required placeholder="name@example.com">
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Отправить код <span>↗</span></button>
      </form>
    </section>
    <section class="auth-panel" data-auth-view="forgot-confirm" hidden>
      <button class="auth-back" type="button" data-back-login>← Ко входу</button>
      <p class="auth-eyebrow">БЕЗОПАСНОСТЬ АККАУНТА</p>
      <h2 class="auth-heading">Новый пароль</h2>
      <p class="auth-subheading">Введите код из письма и задайте новый пароль.</p>
      <div class="auth-dev-code" data-forgot-dev-code hidden></div>
      <form class="auth-form" data-forgot-confirm-form>
        <label class="auth-field">Email
          <input name="email" type="email" autocomplete="email" readonly required>
        </label>
        <label class="auth-field">Код подтверждения
          <input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="000000">
        </label>
        <label class="auth-field">Новый пароль
          <input name="new_password" type="password" autocomplete="new-password" required minlength="6" maxlength="128">
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Сохранить новый пароль <span>↗</span></button>
      </form>
    </section>`;
}

function authModalMarkup() {
  return `<div class="auth-modal">
    ${loginMarkup()}
    ${registrationStartMarkup()}
    ${registrationCodeMarkup()}
    ${forgotMarkup()}
  </div>`;
}

function openAuthDialog(gate) {
  if (!window.PulseCore) return null;
  const overlay = authDialog?.closest(".modal-backdrop");
  if (authDialog?.isConnected && overlay && !overlay.classList.contains("is-closing")) {
    setAuthGate(gate);
    return authDialog;
  }
  authDialog = window.PulseCore.openModal(authModalMarkup(), { maxWidth: "480px" });
  bindAuthDialog(authDialog);
  setAuthGate(gate);
  return authDialog;
}

function setAuthGate(gate) {
  authGateOpen = gate;
  document.body.classList.toggle("auth-locked", gate);
  const overlay = authDialog?.closest(".modal-backdrop");
  if (!overlay) return;
  overlay.classList.toggle("auth-gate-overlay", gate);
  if (overlay.dataset.gateClickGuard === "true") return;
  overlay.dataset.gateClickGuard = "true";
  overlay.addEventListener(
    "click",
    (event) => {
      if (authGateOpen && event.target === overlay) event.stopImmediatePropagation();
    },
    true,
  );
}

function showAuthView(view, gate = authGateOpen) {
  const dialog = openAuthDialog(gate);
  if (!dialog) return null;
  for (const panel of dialog.querySelectorAll("[data-auth-view]")) {
    const active = panel.dataset.authView === view;
    panel.hidden = !active;
    panel.classList.toggle("is-active", active);
  }
  const selectedTab = view === "register" || view === "register-code" ? "register" : "login";
  for (const tab of dialog.querySelectorAll("[data-auth-tab]")) {
    const active = tab.dataset.authTab === selectedTab;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
  const activeError = dialog
    .querySelector(`[data-auth-view="${view}"]`)
    ?.querySelector("[data-auth-error]");
  if (activeError) activeError.textContent = "";
  return dialog;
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

function bindAuthDialog(dialog) {
  dialog.querySelectorAll("[data-auth-tab]").forEach((tab) => {
    tab.addEventListener("click", () => showAuthView(tab.dataset.authTab));
  });
  dialog.querySelector("[data-forgot]").addEventListener("click", showForgotRequest);
  dialog.querySelectorAll("[data-back-login]").forEach((button) => {
    button.addEventListener("click", () => showLogin(authGateOpen));
  });
  dialog.querySelector("[data-register-back]").addEventListener("click", showRegistrationStart);

  dialog.querySelector("[data-login-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    const rememberMe = form.elements.remember_me.checked;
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
    }
  });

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
    const draft = {
      email: values.email,
      username: values.username.toLowerCase(),
      display_name: values.display_name,
      password: values.password,
    };
    try {
      const result = await request("/api/auth/register/request-code", {
        method: "POST",
        body: draft,
      });
      registrationDraft = draft;
      showRegistrationCode(result);
    } catch (error) {
      setFormError(form, error);
    }
  });

  dialog.querySelector("[data-register-confirm]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
      const response = await request("/api/auth/register/confirm", {
        method: "POST",
        body: { ...registrationDraft, code: form.elements.code.value },
      });
      registrationDraft = null;
      acceptSession(response, true);
    } catch (error) {
      setFormError(form, error);
    }
  });

  dialog.querySelector("[data-forgot-request-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const email = form.elements.email.value.trim();
    try {
      const result = await request("/api/auth/password/request-code", {
        method: "POST",
        body: { email },
      });
      showForgotConfirm(email, result);
    } catch (error) {
      setFormError(form, error);
    }
  });

  dialog.querySelector("[data-forgot-confirm-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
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
    }
  });
}

function showLogin(gate = false) {
  return showAuthView("login", gate);
}

function showRegistrationStart() {
  return showAuthView("register");
}

function showRegistrationCode(result = {}) {
  if (!registrationDraft) return showRegistrationStart();
  const dialog = showAuthView("register-code");
  dialog.querySelector("[data-register-email]").textContent = registrationDraft.email;
  const devCode = dialog.querySelector("[data-register-dev-code]");
  const codeInput = dialog.querySelector("[data-register-confirm] [name=code]");
  devCode.hidden = !result.dev_code;
  if (result.dev_code) {
    devCode.textContent = `Код подтверждения: ${result.dev_code}`;
    codeInput.value = result.dev_code;
  } else {
    codeInput.value = "";
  }
}

function showForgotRequest() {
  const dialog = showAuthView("forgot-request");
  dialog.querySelector("[data-forgot-request-form] [name=email]").value = "";
}

function showForgotConfirm(email, result = {}) {
  const dialog = showAuthView("forgot-confirm");
  const form = dialog.querySelector("[data-forgot-confirm-form]");
  form.elements.email.value = email;
  form.elements.code.value = result.dev_code || "";
  const devCode = dialog.querySelector("[data-forgot-dev-code]");
  devCode.hidden = !result.dev_code;
  if (result.dev_code) {
    devCode.textContent = `Код подтверждения: ${result.dev_code}`;
  }
}

function acceptSession(response, rememberMe) {
  saveToken(response.access_token, rememberMe);
  currentUser = response.user;
  authGateOpen = false;
  document.body.classList.remove("auth-locked");
  authDialog = null;
  window.PulseCore.closeModal();
  renderProfileButton();
  publishAuthState();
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

function aboutMarkup() {
  return `
    <div class="auth-info-panel">
      <div class="auth-info-mark">✦</div>
      <p class="auth-eyebrow">PULSECHAT</p>
      <h3>Общение, созданное вокруг вас.</h3>
      <p>Общайтесь с друзьями, делитесь моментами и оставайтесь на связи.</p>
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
          <div class="auth-code-row"><input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" placeholder="000000" required><button type="button" class="auth-secondary-button" data-request-password-code data-network-mutation>Получить код</button></div>
        </label>
        <label class="auth-field">Новый пароль
          <input name="new_password" type="password" autocomplete="new-password" minlength="6" maxlength="128" required>
        </label>
        <p class="auth-error" data-auth-error role="alert"></p>
        <button class="auth-submit" type="submit">Обновить пароль <span>↗</span></button>
      </form>
    </div>`;
}

function profileMarkup() {
  // Keep secondary and administrative sections inside Settings, not the primary navigation.
  return `
    <div class="auth-modal auth-profile">
      <p class="auth-eyebrow">АККАУНТ PULSECHAT</p>
      <h2 class="auth-heading">Настройки</h2>
      <div class="auth-profile-tabs" role="tablist">
        <button type="button" class="auth-profile-tab is-active" data-profile-tab="profile" aria-selected="true">Профиль</button>
        <button type="button" class="auth-profile-tab" data-profile-tab="about" aria-selected="false">О PulseChat</button>
        <button type="button" class="auth-profile-tab" data-profile-tab="security" aria-selected="false">Безопасность</button>
      </div>
      <section class="auth-profile-panel is-active" data-profile-panel="profile">
        <div class="auth-profile-identity">
          <div class="auth-avatar-preview" data-avatar-preview></div>
          <div><strong data-user-display></strong><span data-user-handle></span></div>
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
      </section>
      <section class="auth-profile-panel" data-profile-panel="about" hidden>${aboutMarkup()}</section>
      <section class="auth-profile-panel" data-profile-panel="security" hidden>${securityMarkup()}</section>
      <div class="auth-profile-footer">
        <button type="button" class="auth-logout" data-logout data-network-mutation>Выйти из аккаунта</button>
      </div>
    </div>`;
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

function syncProfileDialog(dialog, updateForm = false) {
  dialog.querySelector("[data-user-display]").textContent = currentUser.display_name;
  dialog.querySelector("[data-user-handle]").textContent = `@${currentUser.username}`;
  if (updateForm) {
    const form = dialog.querySelector("[data-profile-form]");
    form.elements.display_name.value = currentUser.display_name;
    form.elements.username.value = currentUser.username;
    form.elements.bio.value = currentUser.bio || "";
  }
  renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), currentUser.avatar_url);
}

function setProfileTab(dialog, tabName) {
  for (const panel of dialog.querySelectorAll("[data-profile-panel]")) {
    const active = panel.dataset.profilePanel === tabName;
    panel.hidden = !active;
    panel.classList.toggle("is-active", active);
  }
  for (const tab of dialog.querySelectorAll("[data-profile-tab]")) {
    const active = tab.dataset.profileTab === tabName;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
}

function bindSecurityForm(dialog) {
  const form = dialog.querySelector("[data-security-form]");
  dialog.querySelector("[data-request-password-code]").addEventListener("click", async () => {
    const button = dialog.querySelector("[data-request-password-code]");
    try {
      const result = await request("/api/auth/password/request-code", {
        method: "POST",
        body: {},
      });
      const devCode = dialog.querySelector("[data-security-dev-code]");
      devCode.hidden = !result.dev_code;
      if (result.dev_code) {
        devCode.textContent = `Код подтверждения: ${result.dev_code}`;
        form.elements.code.value = result.dev_code;
      }
      window.PulseCore.showToast({ message: result.message, type: "info" });
    } catch (error) {
      setFormError(form, error);
    } finally {
      button.disabled = false;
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

function bindProfileDialog(dialog) {
  dialog.querySelectorAll("[data-profile-tab]").forEach((button) => {
    button.addEventListener("click", () => setProfileTab(dialog, button.dataset.profileTab));
  });
  dialog.querySelector("[data-logout]").addEventListener("click", logout);
  dialog.querySelector("[data-profile-form]").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    try {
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
      publishAuthState();
      syncProfileDialog(dialog, true);
      window.PulseCore.showToast({ message: "Профиль сохранён.", type: "success" });
    } catch (error) {
      setFormError(form, error);
    }
  });
  dialog.querySelector("[data-avatar-file]").addEventListener("change", async (event) => {
    const input = event.currentTarget;
    const file = input.files?.[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      window.PulseCore.showToast({ message: "Размер аватара не должен превышать 5 МБ.", type: "error" });
      input.value = "";
      return;
    }
    if (activePreviewUrl) URL.revokeObjectURL(activePreviewUrl);
    activePreviewUrl = URL.createObjectURL(file);
    renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), activePreviewUrl);
    const body = new FormData();
    body.append("file", file);
    try {
      currentUser = await request("/api/auth/avatar", { method: "POST", body });
      renderProfileButton();
      publishAuthState();
      if (activePreviewUrl) URL.revokeObjectURL(activePreviewUrl);
      activePreviewUrl = null;
      syncProfileDialog(dialog);
      window.PulseCore.showToast({ message: "Аватар обновлён.", type: "success" });
    } catch (error) {
      window.PulseCore.showToast({ message: errorText(error), type: "error" });
      renderAvatarPreview(dialog.querySelector("[data-avatar-preview]"), currentUser.avatar_url);
    } finally {
      input.value = "";
    }
  });
  bindSecurityForm(dialog);
}

function openProfile(tab = "profile") {
  if (!currentUser) return showLogin(false);
  const overlay = profileDialog?.closest(".modal-backdrop");
  if (!profileDialog?.isConnected || !overlay || overlay.classList.contains("is-closing")) {
    profileDialog = window.PulseCore.openModal(profileMarkup(), { maxWidth: "680px" });
    bindProfileDialog(profileDialog);
    syncProfileDialog(profileDialog, true);
  } else {
    syncProfileDialog(profileDialog);
  }
  setProfileTab(profileDialog, tab);
  document.dispatchEvent(
    new CustomEvent("pulsechat:settings-opened", {
      detail: { dialog: profileDialog },
    }),
  );
  return profileDialog;
}

async function logout() {
  if (!window.confirm("Выйти из аккаунта PulseChat?")) return;
  try {
    await request("/api/auth/logout", { method: "POST" });
  } catch (error) {
    window.PulseCore.showToast({ message: errorText(error), type: "warning" });
  } finally {
    clearToken();
    publishAuthState();
    authGateOpen = false;
    authDialog = null;
    profileDialog = null;
    window.PulseCore.closeModal();
    renderProfileButton();
    showLogin(true);
  }
}

async function initializeAuth() {
  try {
    document.querySelector("[data-settings-open]")?.addEventListener("click", () => {
      if (currentUser) openProfile();
      else showLogin(false);
    });
    renderProfileButton();
    const token = readToken();
    if (token) {
      try {
        currentUser = await request("/api/auth/me");
        renderProfileButton();
        document.body.classList.remove("auth-locked");
        publishAuthState();
        return;
      } catch {
        clearToken();
      }
    }
    document.body.classList.add("auth-locked");
    showLogin(true);
    publishAuthState();
  } finally {
    document.documentElement.classList.remove("pre-auth-lock");
    document.body.classList.remove("app-initializing");
  }
}
document.addEventListener("pulsechat:role-updated", (event) => {
  const payload = event.detail;
  if (!payload || !currentUser || Number(payload.user_id) !== Number(currentUser.id)) return;
  currentUser.global_role = payload.global_role;
  publishAuthState();
});
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeAuth, { once: true });
} else {
  initializeAuth();
}
