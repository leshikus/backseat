// The Backseat ChatGPT helper itself, built into the installed script and also fetched fresh on each page
// load where the page allows it. It holds no key: the installed script passes that in.
// Bump BACKSEAT_CORE_VERSION with every change; the log line shows which version a tab runs.
const BACKSEAT_CORE_VERSION = 13;

function backseatHelper(ENDPOINT, TOKEN, SOURCE) {
  "use strict";
  const POLL_MS = 1000;
  const SETTLE_POLLS = 3; // the text must stay the same this many polls before the reply counts as finished

  // A project shares one switch for all its chats; a chat outside a project has its own.
  function chatKey() {
    const path = location.pathname;
    const project = path.match(/\/g\/(g-p-[0-9a-f]+)/i);
    if (project) return project[1];
    const chat = path.match(/\/c\/([\w-]+)/);
    return chat ? "c/" + chat[1] : null;
  }
  const switchedOn = () => new Set(GM_getValue("chats", []));
  const isOn = () => { const key = chatKey(); return !!key && switchedOn().has(key); };

  function toggle() {
    const key = chatKey();
    if (!key) return;
    const on = switchedOn();
    on.has(key) ? on.delete(key) : on.add(key);
    GM_setValue("chats", [...on]);
    paint();
  }

  const badge = document.createElement("button");
  badge.type = "button";
  badge.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:2147483647;font:12px system-ui,sans-serif;" +
    "padding:4px 10px;border-radius:999px;border:1px solid #8888;color:#fff;cursor:pointer;opacity:.85";
  badge.addEventListener("click", toggle);
  let note = "", noteTimer = 0;

  function paint() {
    const key = chatKey();
    if (!key) {  // home page or a new chat with no address yet: nothing to switch on
      badge.textContent = "Backseat: open a chat" + (note ? " · " + note : "");
      badge.style.background = "#555";
      badge.title = "Open a chat or project, then click here to send its replies to Backseat.";
      return;
    }
    const on = isOn(), what = key.startsWith("g-p-") ? "project" : "chat";
    badge.textContent = "Backseat: " + (on ? "on" : "off") + (note ? " · " + note : "");
    badge.style.background = on ? "#2e7d32" : "#555";
    badge.title = on ? `Finished replies in this ${what} go to Backseat. Click to stop.`
                     : `Click to send finished replies in this ${what} to Backseat.`;
  }

  function flash(text) {  // the last result stays on the badge until the next one
    note = text;
    paint();
  }

  // What the script sees goes to Backseat's log too, since the browser console is out of sight.
  function report(event) {
    console.info("[backseat]", event);
    GM_xmlhttpRequest({
      method: "POST", url: ENDPOINT + "/log", timeout: 5000,
      headers: { "Content-Type": "application/json", "X-Backseat-Token": TOKEN },
      data: JSON.stringify({ event: String(event).slice(0, 300) }),
    });
  }

  function send(question, answer) {
    GM_xmlhttpRequest({
      method: "POST",
      url: ENDPOINT,
      headers: { "Content-Type": "application/json", "X-Backseat-Token": TOKEN },
      data: JSON.stringify({ question: question.slice(0, 3000), answer: answer.slice(0, 20000) }),
      timeout: 5000,
      onload: r => flash(r.status === 200 ? "sent " + new Date().toLocaleTimeString() : r.status === 409 ? "she is off" :
                         r.status === 403 ? "reinstall the script" : "error " + r.status),
      onerror: e => { flash("can't reach Backseat"); console.warn("[backseat] send failed", e); },
      ontimeout: () => flash("can't reach Backseat"),
    });
  }

  // ChatGPT's page markers. The 2026 layout first, then the older one.
  const ASSISTANT = '[data-transcript-key^="assistant-message"], [data-message-author-role="assistant"]';
  const USER = '[data-transcript-key^="user-message"], [data-message-author-role="user"]';
  // ChatGPT shows a Stop button only while it writes: the reliable sign that a reply isn't finished.
  const isWriting = () => !!document.querySelector('[data-testid="stop-button"]') ||
    [...document.querySelectorAll("button[aria-label]")].some(b => /^stop\b/i.test(b.getAttribute("aria-label")));

  function textOf(el) {  // the reply's own text when it is in one block, without the buttons around it
    const inner = el.querySelector("[data-markdown-copy], .markdown");
    const whole = el.innerText.trim();
    const part = inner ? inner.innerText.trim() : "";
    return part.length > whole.length / 2 ? part : whole;
  }

  function questionBefore(el) {
    let question = null;
    for (const user of document.querySelectorAll(USER)) {
      if (user.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) question = user;
    }
    // Screen readers get a hidden "You said:" heading before each question.
    return question ? question.innerText.trim().replace(/^you said:?\s*/i, "") : "";
  }

  // Only replies written while this tab watched are sent, never old ones loaded with a chat. ChatGPT draws
  // old replies empty and fills them in a moment later, so growing text proves nothing; the Stop button does.
  // A reply is live if it is the last one while the Stop button shows, and its element appeared at most a
  // few seconds before (the new reply block can show up just before the button does).
  // Replies are told apart by their page element: they all share one transcript key, and their position
  // changes when an earlier question is edited or regenerated.
  const FRESH_MS = 4000;
  const chatId = () => (location.pathname.match(/\/c\/([\w-]+)/) || [, location.pathname])[1];
  const replies = new WeakMap();
  let current = null;  // the live reply being followed, if any
  let serial = 0;
  let lastSeen = "";

  function poll() {
    if (!badge.isConnected) document.body.appendChild(badge);
    paint();
    const writing = isWriting();
    const all = [...document.querySelectorAll(ASSISTANT)];
    if (!all.length && chatKey()) probeSoon();
    const seen = `${location.pathname}: ${all.length} replies on the page, ChatGPT ${writing ? "writing" : "idle"}`;
    if (seen !== lastSeen) { lastSeen = seen; report(seen); }
    const el = all[all.length - 1];
    if (!el) return;
    let r = replies.get(el);
    if (!r) {
      // A reply ChatGPT redraws as a new element while it is followed stays followed.
      const takeover = current && !current.done && !current.el.isConnected && current.chat === chatId();
      r = { el, chat: chatId(), n: ++serial, text: textOf(el), live: writing || takeover, born: Date.now(), stable: 0, done: false };
      replies.set(el, r);
      if (r.live) {
        current = r;
        report(`new reply #${r.n}, being written${takeover ? " (redrawn)" : ""}`);
      }
      return;
    }
    if (r.done) return;
    if (!r.live && writing && Date.now() - r.born < FRESH_MS) {
      r.live = true;
      current = r;
      report(`new reply #${r.n}, being written`);
    }
    if (!r.live) return;
    const text = textOf(el);
    if (text !== r.text) {
      r.text = text;
      r.stable = 0;
      return;
    }
    r.stable += 1;
    if (r.stable < SETTLE_POLLS || writing || !text) return;
    r.done = true;
    report(`reply #${r.n} finished, ${text.length} chars, switch ${isOn() ? "on: sending" : "off: not sent"}`);
    if (isOn()) send(questionBefore(el), text);
  }

  // Which markers the page is built from: no message text, only attribute names, values and counts.
  let lastProbe = "";
  function probe() {
    const count = sel => document.querySelectorAll(sel).length;
    const values = (attr, limit) => {
      const seen = new Map();
      for (const el of document.querySelectorAll(`[${attr}]`)) {
        const v = el.getAttribute(attr).replace(/[0-9a-f-]{12,}/gi, "#").slice(0, 40);
        seen.set(v, (seen.get(v) || 0) + 1);
      }
      return [...seen].sort((a, b) => b[1] - a[1]).slice(0, limit).map(([v, n]) => `${v}×${n}`).join(", ");
    };
    const names = new Map();
    for (const el of document.querySelectorAll("main *")) {
      for (const a of el.getAttributeNames()) {
        if (a.startsWith("data-")) names.set(a, (names.get(a) || 0) + 1);
      }
    }
    const result = [
      `article ${count("article")}, [data-message-id] ${count("[data-message-id]")}, ` +
        `[data-message-author-role] ${count("[data-message-author-role]")}, .markdown ${count(".markdown")}, ` +
        `main ${count("main")}, iframes ${count("iframe")}`,
      "data-* in main: " + [...names].sort((a, b) => b[1] - a[1]).slice(0, 15).map(([a, n]) => `${a}×${n}`).join(", "),
      "testids: " + values("data-testid", 15),
      "turns: " + values("data-turn", 5),
      "components: " + values("data-d-component", 20),
    ];
    // One line per message block: its own markers and what it holds, never its text.
    const id = v => (v || "").replace(/[0-9a-f-]{12,}/gi, "#").slice(0, 60);
    document.querySelectorAll("[data-transcript-key]").forEach((el, i) => {
      const own = el.getAttributeNames().filter(a => a !== "class" && a !== "style")
        .map(a => `${a}=${id(el.getAttribute(a))}`).join(" ");
      const inner = sel => el.querySelectorAll(sel).length;
      const comps = [...new Set([...el.querySelectorAll("[data-d-component]")].map(e => e.getAttribute("data-d-component")))].slice(0, 8);
      result.push(`block ${i}: <${el.tagName.toLowerCase()} ${own}> chars ${el.innerText.length}, ` +
        `markdown-copy ${inner("[data-markdown-copy]")}, stream-run ${inner("[data-d-stream-run]")}, ` +
        `buttons ${[...el.querySelectorAll("button[aria-label]")].map(b => b.getAttribute("aria-label")).slice(0, 6).join("/")}, ` +
        `components ${comps.join(",")}`);
    });
    const stop = [...document.querySelectorAll("button[aria-label]")].map(b => b.getAttribute("aria-label"))
      .filter(l => /stop|cancel/i.test(l));
    result.push("stop-like buttons: " + (stop.join(", ") || "none"));
    const text = result.join(" | ");
    if (text !== lastProbe) {
      lastProbe = text;
      result.forEach(line => report("probe: " + line));
    }
  }
  // Only when no replies are found, i.e. ChatGPT's layout changed again: tells the log what it is now.
  let probeTimer = 0;
  function probeSoon() {
    if (probeTimer) return;
    probeTimer = setTimeout(() => {
      probeTimer = 0;
      if (!document.querySelector(ASSISTANT)) { try { probe(); } catch (err) { console.warn("[backseat]", err); } }
    }, 5000);
  }

  report(`helper v${BACKSEAT_CORE_VERSION} (${SOURCE || "stored copy"}) running on ${location.pathname}`);
  setInterval(() => {
    try { poll(); } catch (err) { console.warn("[backseat]", err); }
  }, POLL_MS);
  poll();
}
