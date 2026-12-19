(() => {
  const API = "/api/economy";
  let activeModal = null;
  let activeMode = null; // "main" | "wallet" | "wardrobe"
  let currentTab = "shop";
  let walletCache = null;
  let busy = false;
  let renderSeq = 0;

  let shopQuery = "";
  let shopCategory = "all";
  let invCategory = "all";

  const KIND_LABELS = {
    all: "Все",
    license: "Лицензия",
    case: "Кейсы",
    avatar_frame: "Рамки",
    nick_style: "Ники",
    prefix: "Префиксы",
    profile_bg: "Фон профиля",
    message_bg: "Фон сообщений",
    message_effect: "Эффекты",
  };

  function getToken() {
    try {
      return (
        localStorage.getItem("pulsechat_access_token") ||
        sessionStorage.getItem("pulsechat_access_token") ||
        ""
      );
    } catch {
      return "";
    }
  }

  function newIdemKey() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function notify(text) {
    const region = document.getElementById("toast-region");
    if (!region) {
      alert(text);
      return;
    }
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = text;
    region.appendChild(toast);
    setTimeout(() => toast.remove(), 3500);
  }

  async function apiFetch(path, { method = "GET", body = null, idem = false } = {}) {
    const headers = { Authorization: `Bearer ${getToken()}` };
    if (body !== null) headers["Content-Type"] = "application/json";
    if (idem) headers["Idempotency-Key"] = newIdemKey();
    const res = await fetch(`${API}${path}`, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Ошибка ${res.status}`);
    return data;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function closeModal() {
    if (activeModal) {
      activeModal.remove();
      activeModal = null;
    }
    activeMode = null;
    document.body.classList.remove("eco-scroll-lock");
  }

  function renderPreview(kind, payload) {
    const box = el("div", "eco-preview");
    const cls = payload?.css_class || "";
    if (kind === "nick_style") {
      box.appendChild(el("span", cls, "ТвойНик"));
    } else if (kind === "prefix") {
      box.append(el("span", cls, payload?.label || "TAG"), el("span", "", "Имя"));
    } else if (kind === "avatar_frame") {
      const av = el("div", cls, "PC");
      av.style.cssText =
        "width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:700;";
      box.appendChild(av);
    } else if (kind === "profile_bg" || kind === "message_bg" || kind === "message_effect") {
      if (cls) box.classList.add(cls);
      box.textContent = "Предпросмотр";
    } else {
      box.textContent = kind === "case" ? "Случайный дроп" : "Доступ к переводам";
    }
    return box;
  }

  function updateBalanceUI(balance) {
    const text = `${balance} PC`;
    document.querySelectorAll("[data-eco-balance-text]").forEach((n) => {
      n.textContent = text;
    });
  }

  async function refreshBalance() {
    if (!getToken()) return;
    try {
      walletCache = await apiFetch("/wallet");
      updateBalanceUI(walletCache.balance);
    } catch {
      /* ignore when unauthenticated */
    }
  }

  function createCardHeader(title, rarity) {
    const top = el("div", "eco-card-top");
    top.appendChild(el("div", "eco-card-title", title));
    top.appendChild(el("span", `eco-rarity ${rarity || "common"}`, rarity || "common"));
    return top;
  }

  async function renderShop(container, seq) {
    const items = await apiFetch("/catalog");
    if (seq !== renderSeq) return;

    const toolbar = el("div", "eco-toolbar");
    const searchRow = el("div", "eco-search-row");
    const search = el("input", "eco-input");
    search.type = "search";
    search.placeholder = "Поиск по названию, типу или редкости...";
    search.value = shopQuery;

    const chips = el("div", "eco-chips");
    const grid = el("div", "eco-grid");

    const drawGrid = () => {
      const q = shopQuery.trim().toLowerCase();
      const filtered = items.filter((item) => {
        if (shopCategory !== "all" && item.kind !== shopCategory) return false;
        if (!q) return true;
        return (
          item.title.toLowerCase().includes(q) ||
          (item.description || "").toLowerCase().includes(q) ||
          (item.rarity || "").toLowerCase().includes(q) ||
          (KIND_LABELS[item.kind] || item.kind).toLowerCase().includes(q)
        );
      });

      grid.replaceChildren();
      if (!filtered.length) {
        grid.appendChild(el("div", "eco-note", "Ничего не найдено по вашему запросу."));
        return;
      }

      for (const item of filtered) {
        const card = el("div", "eco-card");
        card.appendChild(createCardHeader(item.title, item.rarity));
        const supply = item.max_supply ? ` · ${item.minted_count}/${item.max_supply}` : "";
        card.appendChild(
          el("div", "eco-card-meta", `${KIND_LABELS[item.kind] || item.kind}${supply}`)
        );
        card.appendChild(renderPreview(item.kind, item.style_payload));

        const actions = el("div", "eco-card-actions");
        const btn = el(
          "button",
          "eco-btn",
          item.price > 0 ? `Купить · ${item.price} PC` : "Забрать бесплатно"
        );
        btn.type = "button";
        btn.addEventListener("click", async () => {
          if (busy) return;
          busy = true;
          btn.disabled = true;
          try {
            const res = await apiFetch("/shop/buy", {
              method: "POST",
              body: { item_id: item.id },
              idem: true,
            });
            if (res.case_drop) {
              notify(`Выпало из кейса: ${res.case_drop.title} (${res.case_drop.rarity})!`);
            } else {
              notify("Покупка успешно выполнена!");
            }
            await refreshBalance();
          } catch (err) {
            notify(err.message);
          } finally {
            busy = false;
            btn.disabled = false;
          }
        });
        actions.appendChild(btn);
        card.appendChild(actions);
        grid.appendChild(card);
      }
    };

    const categories = ["all", "avatar_frame", "nick_style", "prefix", "profile_bg", "message_bg", "message_effect", "case", "license"];
    for (const cat of categories) {
      const chip = el("button", cat === shopCategory ? "eco-chip active" : "eco-chip", KIND_LABELS[cat]);
      chip.type = "button";
      chip.addEventListener("click", () => {
        if (shopCategory === cat) return;
        shopCategory = cat;
        chips.querySelectorAll(".eco-chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        drawGrid();
      });
      chips.appendChild(chip);
    }

    search.addEventListener("input", () => {
      shopQuery = search.value;
      drawGrid();
    });

    searchRow.appendChild(search);
    toolbar.append(searchRow, chips);
    container.append(toolbar, grid);
    drawGrid();
  }

  async function renderInventory(container, seq) {
    const inv = await apiFetch("/inventory");
    if (seq !== renderSeq) return;

    const toolbar = el("div", "eco-toolbar");
    const topRow = el("div", "eco-search-row");
    const chips = el("div", "eco-chips");
    const grid = el("div", "eco-grid");

    const equippedKinds = [...new Set(inv.filter((r) => r.is_equipped).map((r) => r.kind))];
    if (equippedKinds.length) {
      const clearAll = el("button", "eco-btn secondary", `Снять всё (${equippedKinds.length})`);
      clearAll.type = "button";
      clearAll.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        clearAll.disabled = true;
        try {
          for (const kind of equippedKinds) {
            await apiFetch("/inventory/equip", {
              method: "POST",
              body: { kind, inventory_item_id: null },
            });
          }
          notify("Вся персонализация снята.");
          await renderCurrentTab();
        } catch (err) {
          notify(err.message);
        } finally {
          busy = false;
        }
      });
      topRow.appendChild(clearAll);
    }

    const categories = ["all", "avatar_frame", "nick_style", "prefix", "profile_bg", "message_bg", "message_effect"];
    const drawInv = () => {
      const filtered = inv.filter((r) => invCategory === "all" || r.kind === invCategory);
      grid.replaceChildren();
      if (!filtered.length) {
        grid.appendChild(el("div", "eco-note", "В этой категории пока пусто."));
        return;
      }

      for (const row of filtered) {
        const card = el("div", row.is_equipped ? "eco-card is-equipped" : "eco-card");
        const serial = row.serial_number ? ` #${row.serial_number}` : "";
        card.appendChild(createCardHeader(`${row.title}${serial}`, row.rarity));
        card.appendChild(
          el(
            "div",
            "eco-card-meta",
            `${KIND_LABELS[row.kind] || row.kind}${row.is_equipped ? " · Надето" : ""}${
              row.is_locked_in_trade ? " · В сделке" : ""
            }`
          )
        );
        card.appendChild(renderPreview(row.kind, row.style_payload));

        const actions = el("div", "eco-card-actions");
        const equipBtn = el(
          "button",
          row.is_equipped ? "eco-btn secondary" : "eco-btn success",
          row.is_equipped ? "Снять" : "Надеть"
        );
        equipBtn.type = "button";
        equipBtn.disabled = row.is_locked_in_trade;
        equipBtn.addEventListener("click", async () => {
          if (busy) return;
          busy = true;
          equipBtn.disabled = true;
          try {
            const res = await apiFetch("/inventory/equip", {
              method: "POST",
              body: {
                kind: row.kind,
                inventory_item_id: row.is_equipped ? null : row.inventory_item_id,
              },
            });
            window.dispatchEvent(
              new CustomEvent("pulse:cosmetics-updated", {
                detail: { equipped_cosmetics: res.equipped_cosmetics || {} },
              })
            );
            await renderCurrentTab();
          } catch (err) {
            notify(err.message);
          } finally {
            busy = false;
            equipBtn.disabled = false;
          }
        });
        actions.appendChild(equipBtn);

        if (row.is_tradable && !row.is_locked_in_trade) {
          const sellBtn = el("button", "eco-btn secondary", "Продать");
          sellBtn.type = "button";
          sellBtn.addEventListener("click", async () => {
            const raw = prompt("Цена продажи в Пульсах (PC):");
            const price = Number(raw);
            if (!Number.isInteger(price) || price <= 0) return;
            try {
              await apiFetch("/market/listings", {
                method: "POST",
                body: { inventory_item_id: row.inventory_item_id, price },
              });
              notify("Лот выставлен на рынок!");
              await renderCurrentTab();
            } catch (err) {
              notify(err.message);
            }
          });
          actions.appendChild(sellBtn);
        }

        card.appendChild(actions);
        grid.appendChild(card);
      }
    };

    for (const cat of categories) {
      const chip = el("button", cat === invCategory ? "eco-chip active" : "eco-chip", KIND_LABELS[cat]);
      chip.type = "button";
      chip.addEventListener("click", () => {
        if (invCategory === cat) return;
        invCategory = cat;
        chips.querySelectorAll(".eco-chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        drawInv();
      });
      chips.appendChild(chip);
    }

    toolbar.append(chips);
    if (topRow.childNodes.length) toolbar.append(topRow);
    container.append(toolbar, grid);
    drawInv();
  }

  async function renderMarket(container, seq) {
    const listings = await apiFetch("/market/listings");
    if (seq !== renderSeq) return;
    if (!listings.length) {
      container.appendChild(el("div", "eco-note", "На рынке пока нет активных лотов."));
      return;
    }
    const grid = el("div", "eco-grid");
    for (const lst of listings) {
      const card = el("div", "eco-card");
      card.appendChild(createCardHeader(lst.item.title, lst.item.rarity));
      card.appendChild(
        el("div", "eco-card-meta", `Продавец: @${lst.seller.username} · ${lst.price} PC`)
      );
      card.appendChild(renderPreview(lst.item.kind, lst.item.style_payload));
      const buyBtn = el("button", "eco-btn", `Купить (эскроу) · ${lst.price} PC`);
      buyBtn.type = "button";
      buyBtn.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        buyBtn.disabled = true;
        try {
          const res = await apiFetch("/trades", {
            method: "POST",
            body: { listing_id: lst.listing_id },
            idem: true,
          });
          notify(`Сделка #${res.deal_id} открыта, средства заморожены в эскроу.`);
          await refreshBalance();
          await renderCurrentTab();
        } catch (err) {
          notify(err.message);
        } finally {
          busy = false;
          buyBtn.disabled = false;
        }
      });
      card.appendChild(buyBtn);
      grid.appendChild(card);
    }
    container.appendChild(grid);
  }

  async function renderWalletContent(container, seq) {
    walletCache = await apiFetch("/wallet");
    if (seq !== renderSeq) return;
    updateBalanceUI(walletCache.balance);

    container.appendChild(
      el(
        "div",
        "eco-note",
        `Баланс: ${walletCache.balance} PC · В эскроу: ${walletCache.escrow_locked} PC · Комиссия: ${(
          walletCache.transfer_fee_bps / 100
        ).toFixed(2)}% · Лицензия: ${walletCache.has_transfer_license ? "активна" : "нет"}`
      )
    );

    container.appendChild(el("div", "eco-section-title", "Пополнение (тестовый режим)"));
    const topupRow = el("div", "eco-row");
    const amtInput = el("input", "eco-input");
    amtInput.type = "number";
    amtInput.placeholder = "Сумма PC";
    amtInput.min = "1";
    const cardInput = el("input", "eco-input");
    cardInput.type = "text";
    cardInput.placeholder = "Любые цифры карты";
    const topupBtn = el("button", "eco-btn success", "Пополнить");
    topupBtn.type = "button";
    topupBtn.addEventListener("click", async () => {
      if (busy) return;
      const amount = Number(amtInput.value);
      if (!Number.isInteger(amount) || amount <= 0) return notify("Введите целую сумму.");
      busy = true;
      topupBtn.disabled = true;
      try {
        await apiFetch("/topup", {
          method: "POST",
          body: { amount, card_number: cardInput.value || "0000" },
          idem: true,
        });
        notify(`Зачислено +${amount} PC`);
        await renderWalletContent(container, ++renderSeq);
      } catch (err) {
        notify(err.message);
      } finally {
        busy = false;
        topupBtn.disabled = false;
      }
    });
    topupRow.append(amtInput, cardInput, topupBtn);
    container.appendChild(topupRow);

    container.appendChild(el("div", "eco-section-title", "Перевод другому пользователю"));
    const trRow = el("div", "eco-row");
    const targetInput = el("input", "eco-input");
    targetInput.type = "text";
    targetInput.placeholder = "@username или #public_id";
    const trAmtInput = el("input", "eco-input");
    trAmtInput.type = "number";
    trAmtInput.placeholder = "Сумма";
    trAmtInput.min = "1";
    const previewBtn = el("button", "eco-btn", "Перевести");
    previewBtn.type = "button";
    previewBtn.addEventListener("click", async () => {
      if (busy) return;
      const amount = Number(trAmtInput.value);
      if (!targetInput.value.trim() || !Number.isInteger(amount) || amount <= 0) {
        return notify("Укажите получателя и целую сумму.");
      }
      try {
        const p = await apiFetch("/transfer/preview", {
          method: "POST",
          body: { target: targetInput.value.trim(), amount },
        });
        const ok = confirm(
          `Перевести ${p.amount} PC пользователю ${p.recipient_display_name} (@${p.recipient_username}, #${p.recipient_public_id})?\nКомиссия: ${p.fee} PC\nИтого спишется: ${p.total} PC`
        );
        if (!ok) return;
        busy = true;
        previewBtn.disabled = true;
        await apiFetch("/transfer/execute", {
          method: "POST",
          body: { recipient_user_id: p.recipient_user_id, amount },
          idem: true,
        });
        notify(`Переведено ${amount} PC!`);
        container.replaceChildren();
        await renderWalletContent(container, ++renderSeq);
      } catch (err) {
        notify(err.message);
      } finally {
        busy = false;
        previewBtn.disabled = false;
      }
    });
    trRow.append(targetInput, trAmtInput, previewBtn);
    container.appendChild(trRow);

    const txs = await apiFetch("/transactions");
    if (seq !== renderSeq) return;
    if (txs.length) {
      container.appendChild(el("div", "eco-section-title", "Последние операции"));
      const list = el("div", "eco-tx-list");
      for (const tx of txs.slice(0, 10)) {
        const row = el("div", "eco-tx-row");
        const sign = tx.amount > 0 ? "+" : "";
        row.appendChild(el("span", "", `${tx.tx_type}`));
        row.appendChild(el("strong", "", `${sign}${tx.amount} PC (итог: ${tx.balance_after})`));
        list.appendChild(row);
      }
      container.appendChild(list);
    }
  }

  async function renderCurrentTab() {
    if (!activeModal) return;
    const seq = ++renderSeq;
    const body = activeModal.querySelector("[data-eco-body]");
    body.replaceChildren(el("div", "eco-card-meta", "Загрузка..."));
    try {
      const wrap = el("div");
      wrap.style.display = "contents";
      if (activeMode === "wallet") {
        await renderWalletContent(wrap, seq);
      } else if (activeMode === "wardrobe") {
        await renderInventory(wrap, seq);
      } else if (currentTab === "shop") {
        await renderShop(wrap, seq);
      } else if (currentTab === "inventory") {
        await renderInventory(wrap, seq);
      } else {
        await renderMarket(wrap, seq);
      }
      if (seq === renderSeq && activeModal) {
        body.replaceChildren(wrap);
      }
    } catch (err) {
      if (seq === renderSeq && activeModal) {
        body.replaceChildren(el("div", "eco-note", err.message));
      }
    }
  }

  function openModal(mode = "main") {
    if (!getToken()) return notify("Сначала войдите в аккаунт.");

    // Закрываем предыдущее окно, если было открыто
    if (activeMode === mode && activeModal) return;
    closeModal();

    activeMode = mode;
    if (mode === "main") currentTab = "shop";

    const backdrop = el("div", "eco-backdrop");
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal();
    });

    const modal = el("div", mode === "wallet" ? "eco-modal eco-modal-compact" : "eco-modal");
    const header = el("div", "eco-header");
    const titles = {
      main: "Магазин и рынок",
      wallet: "Кошелёк · Пополнение и переводы",
      wardrobe: "Персонализация и примерка",
    };
    header.appendChild(el("h3", "", titles[mode] || "Пульсы"));

    const rightWrap = el("div", "eco-row");
    const closeBtn = el("button", "eco-btn secondary", "✕");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", closeModal);
    rightWrap.appendChild(closeBtn);
    header.appendChild(rightWrap);
    modal.appendChild(header);

    if (mode === "main") {
      const tabs = el("div", "eco-tabs");
      const tabDefs = [
        ["shop", "Магазин"],
        ["inventory", "Инвентарь"],
        ["market", "Рынок"],
      ];
      for (const [id, label] of tabDefs) {
        const btn = el("button", id === currentTab ? "eco-tab active" : "eco-tab", label);
        btn.type = "button";
        btn.dataset.ecoTab = id;
        btn.addEventListener("click", () => {
          if (currentTab === id) return; // фикс повторного клика по активной вкладке
          currentTab = id;
          tabs.querySelectorAll("[data-eco-tab]").forEach((t) => {
            t.classList.toggle("active", t.dataset.ecoTab === id);
          });
          renderCurrentTab();
        });
        tabs.appendChild(btn);
      }
      modal.appendChild(tabs);
    }

    const body = el("div", "eco-body");
    body.dataset.ecoBody = "1";
    modal.appendChild(body);
    backdrop.appendChild(modal);

    document.body.classList.add("eco-scroll-lock");
    (document.getElementById("modals-root") || document.body).appendChild(backdrop);
    activeModal = backdrop;

    refreshBalance();
    renderCurrentTab();
  }

  function mountTopbar() {
    const topbar = document.querySelector(".topbar");
    const profileBtn = topbar?.querySelector(".profile-button");
    if (!topbar || topbar.querySelector(".eco-topbar-group")) return;

    const group = el("div", "eco-topbar-group");

    const shopBtn = document.createElement("button");
    shopBtn.type = "button";
    shopBtn.className = "eco-shop-btn";
    shopBtn.title = "Магазин и рынок";
    shopBtn.innerHTML = `
      <svg class="eco-gem-icon" viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
        <path d="M6 3h12l4 6-10 12L2 9l4-6z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>
        <path d="M2 9h20M12 21L8 9l4-6 4 6-4 12z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" opacity="0.7"/>
      </svg>
      <span>Магазин</span>
    `;
    shopBtn.addEventListener("click", () => openModal("main"));

    const walletBtn = document.createElement("button");
    walletBtn.type = "button";
    walletBtn.className = "eco-wallet-pill";
    walletBtn.title = "Пополнение и переводы Пульсов";
    const balText = el("span", "", "0 PC");
    balText.dataset.ecoBalanceText = "1";
    const plus = el("span", "eco-plus-badge", "+");
    walletBtn.append(balText, plus);
    walletBtn.addEventListener("click", () => openModal("wallet"));

    group.append(shopBtn, walletBtn);
    if (profileBtn) topbar.insertBefore(group, profileBtn);
    else topbar.appendChild(group);

    refreshBalance();
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && activeModal) closeModal();
  });

  window.PulseEconomy = {
    open: (mode = "main") => {
      if (mode === "shop" || mode === "inventory" || mode === "market") {
        openModal("main");
        if (currentTab !== mode && activeModal) {
          currentTab = mode;
          activeModal.querySelectorAll("[data-eco-tab]").forEach((t) => {
            t.classList.toggle("active", t.dataset.ecoTab === mode);
          });
          renderCurrentTab();
        }
      } else {
        openModal(mode);
      }
    },
    refreshBalance,
    cosmeticClass(equipped, kind) {
      return equipped?.[kind]?.style_payload?.css_class || "";
    },
    prefixBadge(equipped) {
      const p = equipped?.prefix?.style_payload;
      if (!p) return null;
      const badge = document.createElement("span");
      badge.className = p.css_class || "";
      badge.textContent = p.label || "";
      return badge;
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountTopbar);
  } else {
    mountTopbar();
  }
})();