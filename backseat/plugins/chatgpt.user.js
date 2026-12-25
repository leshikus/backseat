// ==UserScript==
// @name         Backseat: ChatGPT replies
// @namespace    backseat.local
// @version      __VERSION__
// @description  Sends finished ChatGPT replies from the chats and projects you switch on to Backseat, which retells what is worth saying on stream.
// @match        https://chatgpt.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      127.0.0.1
// @connect      localhost
// @sandbox      DOM
// @updateURL    __BASE__chatgpt.user.js
// @downloadURL  __BASE__chatgpt.user.js
// @run-at       document-idle
// ==/UserScript==
// Served by Backseat: its address, key and the helper code (chatgpt.core.js) are filled in.
// On each page load it first tries the newest helper code from Backseat, so a change needs only a reload;
// where the page's security rules forbid that, it runs the copy built in here, which Tampermonkey's
// "Check for userscript updates" refreshes. Reinstall it after deleting .advice-token.

__CORE__

(() => {
  const ENDPOINT = "__BASE__api/advice";
  const TOKEN = "__TOKEN__";
  const builtIn = why => backseatHelper(ENDPOINT, TOKEN, `built-in copy v${BACKSEAT_CORE_VERSION}; ${why}`);
  GM_xmlhttpRequest({
    method: "GET", url: "__BASE__chatgpt.core.js?t=" + Date.now(), timeout: 5000,
    onload: r => {
      if (r.status !== 200) return builtIn("Backseat answered " + r.status);
      let fresh;
      try {
        fresh = new Function("GM_xmlhttpRequest", "GM_getValue", "GM_setValue", "GM_info",
                             r.responseText + "\nreturn backseatHelper;")(GM_xmlhttpRequest, GM_getValue, GM_setValue, GM_info);
      } catch (err) {
        return builtIn("newest can't run here: " + String(err.message).slice(0, 80));
      }
      fresh(ENDPOINT, TOKEN, "fresh from Backseat");
    },
    onerror: () => builtIn("Backseat isn't running"),
    ontimeout: () => builtIn("Backseat isn't running"),
  });
})();
