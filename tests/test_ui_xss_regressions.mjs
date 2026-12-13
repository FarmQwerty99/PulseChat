import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const ROOT = process.cwd();

function readRepoFile(relativePath) {
  return fs.readFileSync(path.join(ROOT, relativePath), "utf8");
}

function extractFunctionSource(source, name) {
  const marker = `function ${name}(`;
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `Function ${name} must exist`);
  let parenDepth = 0;
  let paramsClosed = false;
  let depth = 0;
  let inBody = false;
  for (let i = start + marker.length - 1; i < source.length; i += 1) {
    const ch = source[i];
    if (!paramsClosed) {
      if (ch === "(") {
        parenDepth += 1;
      } else if (ch === ")") {
        parenDepth -= 1;
        if (parenDepth === 0) {
          paramsClosed = true;
        }
      }
      continue;
    }
    if (ch === "{") {
      depth += 1;
      inBody = true;
    } else if (ch === "}") {
      depth -= 1;
      if (inBody && depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  throw new Error(`Unclosed function body for ${name}`);
}

test("chat.js renders group descriptions with textContent and never innerHTML", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const fnSource = extractFunctionSource(chatJs, "renderGroupDescription");

  const innerHtmlWrites = [];
  const createdElements = [];
  const fakeDocument = {
    createElement(tag) {
      const el = {
        tagName: tag.toUpperCase(),
        className: "",
        textContent: "",
      };
      Object.defineProperty(el, "innerHTML", {
        set(val) {
          innerHtmlWrites.push(val);
        },
        get() {
          return "";
        },
      });
      createdElements.push(el);
      return el;
    },
  };
  let replacedWith = [];
  const container = {
    replaceChildren(...nodes) {
      replacedWith = nodes;
    },
  };

  const context = { document: fakeDocument };
  vm.runInNewContext(`${fnSource}`, context);

  const payload = '</textarea><img src=x onerror=alert(1)>';
  context.renderGroupDescription(container, payload);

  assert.equal(innerHtmlWrites.length, 0);
  assert.equal(replacedWith.length, 1);
  assert.equal(replacedWith[0].className, "chat-drawer-desc-text");
  assert.equal(replacedWith[0].textContent, payload);
});

test("chat.js no longer interpolates group title/description or user display_name into innerHTML", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const openGroupSource = extractFunctionSource(chatJs, "openGroupInfoModal");

  assert.equal(openGroupSource.includes("${chat.title"), false);
  assert.equal(openGroupSource.includes("${chat.description"), false);
  assert.equal(openGroupSource.includes("${(chat.title"), false);
  assert.equal(chatJs.includes("descView.innerHTML"), false);
  assert.equal(chatJs.includes("btn.innerHTML"), false);
  assert.equal(/innerHTML\s*=\s*`[^`]*\$\{(user|group)\./s.test(chatJs), false);
});

test("admin.js validates media_url protocols and escapes report fields", () => {
  const adminJs = readRepoFile("plugins/admin/static/admin.js");
  const escapeSource = extractFunctionSource(adminJs, "escapeHtml");
  const safeMediaSource = extractFunctionSource(adminJs, "safeMediaHref");
  const renderReportSource = extractFunctionSource(adminJs, "renderReport");

  const context = {
    URL,
    window: { location: { origin: "https://pulse.example" } },
    REASON_LABELS: { spam: "Спам" },
    formatDate: () => "2026-12-12",
  };
  vm.runInNewContext(`${escapeSource}\n${safeMediaSource}\n${renderReportSource}`, context);

  assert.equal(context.safeMediaHref("javascript:alert(1)"), null);
  assert.equal(context.safeMediaHref("data:text/html,<script>alert(1)</script>"), null);
  assert.equal(
    context.safeMediaHref("/media/1/photo.png"),
    "https://pulse.example/media/1/photo.png",
  );
  assert.equal(
    context.safeMediaHref("https://cdn.example.com/pic.png"),
    "https://cdn.example.com/pic.png",
  );

  const html = context.renderReport({
    id: 7,
    status: "pending",
    created_at: "2026-12-12T00:00:00Z",
    reason: "spam",
    target_username: '<img src=x onerror="alert(1)">',
    reporter_username: "<script>alert(2)</script>",
    details: '"><svg onload=alert(3)>',
    message_id: 42,
    message_snapshot: {
      content: "<b>bad</b>",
      media_url: "javascript:alert(1)",
    },
  });

  assert.equal(html.includes("javascript:alert(1)"), false);
  assert.equal(html.includes("<img "), false);
  assert.equal(html.includes("<script>"), false);
  assert.equal(html.includes("<svg "), false);
  assert.equal(html.includes("&lt;b&gt;bad&lt;/b&gt;"), true);
});

test("chat.js mergeIntoMessages sorts confirmed messages numerically by id and keeps pending at end", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const isPendingSource = extractFunctionSource(chatJs, "isLocalPendingMessage");
  const mergeSource = extractFunctionSource(chatJs, "mergeIntoMessages");

  const context = {};
  vm.runInNewContext(`${isPendingSource}\n${mergeSource}`, context);

  const items = [
    { id: "optimistic-1", pending: true, created_at: "2026-12-12T10:00:00Z" },
    { id: 12, created_at: "2026-12-12T09:59:00Z" },
    { id: 2, created_at: "2026-12-12T10:05:00Z" },
  ];
  context.mergeIntoMessages(items, { id: 5, created_at: "2026-12-12T09:50:00Z" });
  context.mergeIntoMessages(items, { id: "optimistic-2", pending: true, created_at: "2026-12-12T10:01:00Z" });

  assert.deepEqual(
    items.map((m) => m.id),
    [2, 5, 12, "optimistic-1", "optimistic-2"],
  );
});

test("chat.js updateTypingIndicator avoids DOM re-render when status text has not changed", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const formatSource = extractFunctionSource(chatJs, "formatActivityText");
  const updateSource = extractFunctionSource(chatJs, "updateTypingIndicator");

  let replaceCalls = 0;
  const indicator = {
    hidden: true,
    replaceChildren() {
      replaceCalls += 1;
    },
    append() {},
  };

  const typingUsers = new Map([[1, { id: 1, display_name: "Alice" }]]);
  const recordingUsers = new Map();
  const context = {
    typingUsers,
    recordingUsers,
    lastActivitySignature: "",
    chatRoot: {
      querySelector(sel) {
        return sel === "[data-chat-typing]" ? indicator : null;
      },
    },
    buildActivityBlock: () => ({}),
  };
  vm.runInNewContext(`${formatSource}\n${updateSource}`, context);

  context.updateTypingIndicator();
  assert.equal(replaceCalls, 1);
  assert.equal(indicator.hidden, false);

  // Repeated keepalive with identical status text must not re-render DOM
  context.updateTypingIndicator();
  context.updateTypingIndicator();
  assert.equal(replaceCalls, 1);

  // Adding a second typing user changes text -> triggers one re-render
  typingUsers.set(2, { id: 2, display_name: "Bob" });
  context.updateTypingIndicator();
  assert.equal(replaceCalls, 2);

  // Clearing resets indicator
  typingUsers.clear();
  context.updateTypingIndicator();
  assert.equal(replaceCalls, 3);
  assert.equal(indicator.hidden, true);
});

test("chat.js syncChatMembershipUI toggles composer and inactive banner for removed group members", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const syncSource = extractFunctionSource(chatJs, "syncChatMembershipUI");

  const form = { hidden: false };
  const banner = { hidden: true };
  let clearedReply = false;
  const context = {
    chatRoot: {
      querySelector(sel) {
        if (sel === "[data-chat-form]") return form;
        if (sel === "[data-chat-inactive-banner]") return banner;
        return null;
      },
    },
    setReplyTarget(val) {
      if (val === null) clearedReply = true;
    },
  };
  vm.runInNewContext(syncSource, context);

  context.syncChatMembershipUI({ id: 1, type: "group", is_member: false });
  assert.equal(form.hidden, true);
  assert.equal(banner.hidden, false);
  assert.equal(clearedReply, true);

  context.syncChatMembershipUI({ id: 1, type: "group", is_member: true });
  assert.equal(form.hidden, false);
  assert.equal(banner.hidden, true);
});

test("chat.js group drawer clears addResults and has no innerHTML for user/group fields", () => {
  const chatJs = readRepoFile("plugins/chat/static/chat.js");
  const openGroupSource = extractFunctionSource(chatJs, "openGroupInfoModal");

  assert.equal(openGroupSource.includes("addResults.replaceChildren()"), true);
  assert.equal(openGroupSource.includes("addResults.innerHTML"), false);
  assert.equal(openGroupSource.includes("roleSelect.innerHTML"), false);
  assert.equal(openGroupSource.includes('kind", "image"'), true);
  assert.equal(openGroupSource.includes("/api/media/upload"), true);
});
