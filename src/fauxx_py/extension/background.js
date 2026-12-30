// fauxx-py decoys: loads the pages your own fauxx-py server asks for, in a hidden tab of a container of its own.
// The server decides everything (topics, pacing, safety lists, backoff). This side never reads your other tabs, never
// changes how Firefox presents itself, and never answers a captcha. If you say so in the dashboard, it accepts the cookie
// banners of decoy pages, in the container only. The one page it writes on is your fauxx-py dashboard,
// to say that it is installed.
"use strict";

const NAV_TIMEOUT_MS = 30000, POLL_TIMEOUT_MS = 25000, CHECK_TIMEOUT_MS = 5000, ORPHAN_MS = 120000, MAX_LINKS = 60;
const BANNER_MS = 3000, BANNER_SEARCH_MS = 25000, BANNER_STEP_MS = 500, AFTER_BANNER_MS = 8000;
// a page can freeze its process with heavy scripts, and then nothing that touches its tab ever ends
const STEP_MS = 5000, CLOSE_MS = 3000, RUN_MS = 44000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class Stuck extends Error {}

async function within(ms, promise) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Stuck("the page stopped responding")), ms); });
  try { return await Promise.race([promise, late]); } finally { clearTimeout(timer); }
}

let config = { server: "", key: "", client: "", paused: false, persona: "", container: "" };
let state = "off";          // off | connected | retrying | refused | busy_elsewhere | paused, shown in the popup
let done = 0, problem = "";
let banners = 0;            // accepted and not yet told to the server
let wake = () => {};
let decoy = null;           // the open decoy tab: { id, openedAt, visited, verdicts, images, nav, listeners }

async function save(changes) {
  Object.assign(config, changes);
  await browser.storage.local.set(changes);
}

// the server ----------------------------------------------------------------------------------------------------
async function call(path, body, timeout) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeout);
  try {
    const response = await fetch(`${config.server}/api/extension/${path}`, {
      method: "POST", credentials: "omit", cache: "no-store", redirect: "error", signal: abort.signal,
      headers: { "Content-Type": "application/json", "Authorization": `Bearer ${config.key}` },
      body: JSON.stringify({ client: config.client, version: browser.runtime.getManifest().version, ...body })
    });
    if (!response.ok) throw Object.assign(new Error(`HTTP ${response.status}`), { status: response.status });
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

// telling the dashboard ----------------------------------------------------------------------------------------------
// Only the paired server's own page is told; before pairing, a fauxx-py page on a local address. No other site can know.
const LOCAL = /^(localhost|127\.[\d.]+|\[::1\]|10\.[\d.]+|192\.168\.[\d.]+|172\.(1[6-9]|2\d|3[01])\.[\d.]+|[\w-]+\.local)$/;

async function pairingId() {   // the server names a pairing the same way (pairings.py)
  if (!config.key || state === "refused") return "";
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(config.key));
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, "0")).join("").slice(0, 12);
}

async function announce(tabId, address) {
  let url;
  try { url = new URL(address); } catch (e) { return; }
  if (decoy && decoy.id === tabId) return;
  if (!/^https?:$/.test(url.protocol) || (config.server ? url.origin !== config.server : !LOCAL.test(url.hostname))) return;
  const mark = JSON.stringify({ version: browser.runtime.getManifest().version, id: await pairingId() });
  await browser.tabs.executeScript(tabId, { runAt: "document_end", code: `if (document.querySelector('meta[name="fauxx-py"]'))
    document.documentElement.dataset.fauxxDecoys = ${JSON.stringify(mark)}; 0` }).catch(() => {});
}

async function announceAll() {
  for (const tab of await browser.tabs.query({ url: ["http://*/*", "https://*/*"] })) announce(tab.id, tab.url);
}

browser.webNavigation.onDOMContentLoaded.addListener((d) => { if (d.frameId === 0) announce(d.tabId, d.url); });

async function loop() {
  let wait = 2000;
  for (;;) {
    if (!config.key || config.paused || state === "refused") {
      if (state !== "refused") state = config.key ? "paused" : "off";
      await closeDecoy();
      await new Promise((resolve) => { wake = resolve; setTimeout(resolve, 5000); });
      wait = 2000;
      continue;
    }
    const key = config.key;
    try {
      const { command } = await call("next", {}, POLL_TIMEOUT_MS);
      state = "connected";
      wait = 2000;
      if (!command || key !== config.key) continue;
      const result = { ...await run(command), banners };
      banners = 0;
      await call("result", { id: command.id, result }, CHECK_TIMEOUT_MS * 2);
    } catch (error) {
      if (key !== config.key) continue;
      if (error.status === 401) { state = "refused"; announceAll(); continue; }
      state = error.status === 409 ? "busy_elsewhere" : "retrying";
      await sleep(wait);
      wait = Math.min(wait * 2, 60000);
    }
  }
}

async function run(command) {
  clearTimeout(run.orphan);
  run.orphan = setTimeout(closeDecoy, ORPHAN_MS);   // the server went away in the middle of a session
  try {
    return await within(RUN_MS, carryOut(command));
  } catch (error) {
    problem = String(error && error.message || error).slice(0, 200);
    if (!(error instanceof Stuck)) return { error: "unavailable", detail: problem };
    await closeDecoy();   // the next page gets a tab of its own
    return command.type === "links" ? { links: [], detail: problem } : { error: "stuck", detail: problem, url: command.url };
  }
}

async function carryOut(command) {
  if (command.type === "goto") return await navigate(command, (tab) => browser.tabs.update(tab.id, { url: command.url }));
  if (command.type === "click") return await navigate(command, (tab) => click(tab, command.url));
  if (command.type === "links") return { links: await within(STEP_MS, links()) };
  if (command.type === "close") { await afterBanner(); await closeDecoy(); return {}; }
  return { error: "unavailable", detail: `this extension does not know "${command.type}": update it` };
}

// the container: one per persona, so its cookies never mix with yours, and they go away with the persona ------------
async function container(persona) {
  if (config.container && config.persona === persona) {
    try { await browser.contextualIdentities.get(config.container); return config.container; } catch (e) { /* deleted */ }
  }
  await dropContainer();
  const made = await browser.contextualIdentities.create({ name: "fauxx-py", color: "toolbar", icon: "fence" });
  await save({ container: made.cookieStoreId, persona });
  return made.cookieStoreId;
}

async function dropContainer() {
  if (!config.container) return;
  await closeDecoy();
  try { await browser.contextualIdentities.remove(config.container); } catch (e) { /* already gone */ }
  await save({ container: "", persona: "" });
}

// the decoy tab ---------------------------------------------------------------------------------------------------
async function open(command) {
  const store = await container(command.persona);
  if (decoy) { decoy.images = command.images; return decoy; }
  // never without the container: a failure here is reported, the page is not opened anywhere else
  const tab = await browser.tabs.create({ url: "about:blank", active: false, cookieStoreId: store });
  if (tab.cookieStoreId !== store) { await browser.tabs.remove(tab.id); throw new Error("the container is not available"); }
  const mine = { id: tab.id, store, openedAt: Date.now(), visited: new Set(), verdicts: new Map(), images: command.images, nav: null, listeners: [] };
  decoy = mine;
  await browser.tabs.update(tab.id, { muted: true });
  await browser.tabs.hide(tab.id);
  const listen = (event, handler, extra) => {
    // the filter keeps every other tab of this Firefox out of sight of these listeners
    event.addListener(handler, { urls: ["<all_urls>"], tabId: tab.id }, ...(extra ? [extra] : []));   // Firefox refuses an undefined one
    mine.listeners.push(() => event.removeListener(handler));
  };
  listen(browser.webRequest.onBeforeRequest, (d) => beforeRequest(mine, d), ["blocking"]);
  listen(browser.webRequest.onHeadersReceived, (d) => headers(mine, d), ["blocking", "responseHeaders"]);
  listen(browser.webRequest.onResponseStarted, (d) => { if (d.type === "main_frame" && current(mine, d)) mine.nav.status = d.statusCode; });
  listen(browser.webRequest.onErrorOccurred, (d) => {
    // an aborted load is usually a page replacing itself: the next load, or the timeout, settles it
    if (d.type === "main_frame" && current(mine, d) && d.error !== "NS_BINDING_ABORTED") {
      settle(mine, { error: /UNKNOWN_HOST/.test(d.error) ? "dns" : "network", detail: d.error, url: d.url });
    }
  });
  return mine;
}

// a late event of the page before must not settle this one
const current = (tab, d) => !!tab.nav && tab.nav.request === d.requestId;

function settle(tab, result) {
  if (tab.nav) tab.nav.resolve(result);
}

async function beforeRequest(tab, d) {
  if (tab.nav) try { tab.nav.hosts.add(new URL(d.url).hostname); } catch (e) { /* not a host */ }
  if (d.type === "main_frame" || d.type === "sub_frame") {
    if (d.type === "main_frame") {
      tab.visited.add(d.url);
      if (tab.nav) tab.nav.request = d.requestId;
    }
    if (await blocked(tab, d.url)) {
      if (d.type === "main_frame") settle(tab, { error: "blocked", url: d.url });
      return { cancel: true };
    }
  } else if (!tab.images && (d.type === "image" || d.type === "imageset")) {
    return { cancel: true };
  }
  return {};
}

async function blocked(tab, url) {
  if (!tab.verdicts.has(url)) {
    try {
      tab.verdicts.set(url, (await call("check", { url }, CHECK_TIMEOUT_MS)).blocked !== false);
    } catch (e) {
      return true;   // no answer, no visit
    }
  }
  return tab.verdicts.get(url);
}

function headers(tab, d) {
  if (d.type !== "main_frame") return {};
  if (tab.nav) tab.nav.status = d.statusCode;
  if (d.statusCode >= 300 && d.statusCode < 400) return {};
  const value = (name) => ((d.responseHeaders.find((h) => h.name.toLowerCase() === name) || {}).value || "").toLowerCase();
  const type = value("content-type");
  if (value("content-disposition").startsWith("attachment") || (type && !/html|xml|text\/plain/.test(type))) {
    settle(tab, { error: "blocked", detail: "download", url: d.url });
    return { cancel: true };
  }
  return {};
}

// Banners often come several seconds late, so the search goes on during the whole visit; the server's answer waits for it only
// a little (BANNER_MS). A page that has just been accepted stays open for a while: only now does it load its trackers and ads.
async function acceptCookies(tab, nav) {
  for (const end = Date.now() + BANNER_SEARCH_MS; Date.now() < end; await sleep(BANNER_STEP_MS)) {
    if (decoy !== tab || tab.visit !== nav) return;
    const pressed = await browser.tabs.executeScript(tab.id, { file: "consent.js", allFrames: true, matchAboutBlank: true, runAt: "document_end" })
      .catch(() => []);   // the page is being replaced
    if (pressed.includes(true)) { banners += 1; tab.acceptedAt = Date.now(); return; }
  }
}

async function afterBanner() {
  if (decoy && decoy.acceptedAt) await sleep(Math.max(0, decoy.acceptedAt + AFTER_BANNER_MS - Date.now()));
}

async function navigate(command, start) {
  await afterBanner();
  const tab = await open(command);
  tab.acceptedAt = 0;
  tab.verdicts.set(command.url, false);   // the server checked this one before asking for it
  const nav = { request: null, status: null, hosts: new Set() };
  tab.visit = nav;   // ends the search for a banner on the page before
  const settled = new Promise((resolve) => { nav.resolve = resolve; });
  tab.nav = nav;
  const timer = setTimeout(() => nav.resolve({ error: "timeout" }), NAV_TIMEOUT_MS);
  try {
    if (await within(STEP_MS, start(tab)) === false) return { error: "missing", url: command.url };
    const result = await settled;
    if (!result.error) done += 1;
    if (!result.error && command.consent === true) await Promise.race([acceptCookies(tab, nav), sleep(BANNER_MS)]);
    return { url: command.url, status: nav.status, hosts: [...nav.hosts], ...result };
  } finally {
    clearTimeout(timer);
    tab.nav = null;
  }
}

browser.webNavigation.onDOMContentLoaded.addListener((d) => {
  if (decoy && d.tabId === decoy.id && d.frameId === 0) settle(decoy, { url: d.url });
}, { url: [{ schemes: ["http", "https"] }] });

for (const event of [browser.webNavigation.onCommitted, browser.webNavigation.onHistoryStateUpdated]) {
  event.addListener((d) => { if (decoy && d.tabId === decoy.id && d.frameId === 0) decoy.visited.add(d.url); });
}

browser.tabs.onCreated.addListener((tab) => {   // a decoy page opening a window
  if (decoy && tab.openerTabId === decoy.id) browser.tabs.remove(tab.id).catch(() => {});
});

browser.tabs.onRemoved.addListener((id) => {
  if (decoy && id === decoy.id) {
    settle(decoy, { error: "unavailable", detail: "the decoy tab was closed" });
    release(decoy);
  }
});

async function links() {
  if (!decoy) return [];
  const [found] = await browser.tabs.executeScript(decoy.id, { code: `(() => { const a = [];
    for (const l of document.links) { if (a.length >= ${MAX_LINKS}) break;
      if (l.href.startsWith("http")) a.push({ h: l.href, t: (l.innerText || l.getAttribute("aria-label") || l.title || "")
        .replace(/\\s+/g, " ").trim().substring(0, 200) }); }
    return a; })()` });
  return found || [];
}

async function click(tab, href) {
  const [found] = await browser.tabs.executeScript(tab.id, { code: `(() => {
    for (const l of document.links) if (l.href === ${JSON.stringify(href)}) { l.target = "_self"; l.click(); return true; }
    return false; })()` });
  return found === true;
}

// leaving no trace in the user's own history, closed tabs or tab strip ------------------------------------------------
function release(tab) {
  tab.listeners.forEach((stop) => stop());
  tab.listeners = [];
  if (decoy === tab) decoy = null;
  setTimeout(() => forget(tab).catch((e) => { problem = String(e.message || e); }), 1000);   // both lists are written a moment later
}

async function closeDecoy() {
  if (!decoy) return;
  const tab = decoy;
  // a frozen page delays its own closing: Firefox finishes it on its own
  await within(CLOSE_MS, browser.tabs.remove(tab.id)).catch(() => {});
  if (decoy === tab) release(tab);
}

async function forget(tab) {
  for (const { tab: closed } of await browser.sessions.getRecentlyClosed()) {
    // this list does not name the container, so: a hidden tab, on an address the decoy visited
    if (closed && closed.hidden && tab.visited.has(closed.url)) await browser.sessions.forgetClosedTab(closed.windowId, closed.sessionId);
  }
  for (const url of tab.visited) {
    if (!/^https?:/.test(url)) continue;
    const visits = await browser.history.getVisits({ url });
    // an address you had visited yourself stays in your history
    if (visits.length && visits.every((v) => v.visitTime >= tab.openedAt - 1000)) await browser.history.deleteUrl({ url });
  }
}

// the popup ---------------------------------------------------------------------------------------------------------
function parseCode(text) {
  let url;
  try { url = new URL(String(text).trim()); } catch (e) { return null; }
  const key = url.hash.slice(1);
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
  if (!/^[\w-]{20,}$/.test(key) || !(url.protocol === "https:" || (url.protocol === "http:" && local))) return null;
  return { server: url.origin, key };
}

browser.runtime.onMessage.addListener(async (message) => {
  if (message.type === "pair") {
    const code = parseCode(message.code);
    if (!code) return { error: "bad_code" };
    await save({ ...code, client: crypto.randomUUID(), paused: false });
    state = "retrying"; problem = ""; wake(); announceAll();
  } else if (message.type === "pause") {
    await save({ paused: message.on }); wake();
  } else if (message.type === "forget") {
    await save({ key: "" });
    await announceAll();   // while the server is still known
    await save({ server: "" });
    state = "off"; wake();
    await dropContainer();
  }
  return { state: config.key && config.paused ? "paused" : state, server: config.server, paused: config.paused, done, problem };
});

(async () => {
  Object.assign(config, await browser.storage.local.get(Object.keys(config)));
  if (config.container) {   // a decoy tab brought back by session restore
    const left = await browser.tabs.query({ cookieStoreId: config.container }).catch(() => []);
    await browser.tabs.remove(left.map((t) => t.id)).catch(() => {});
  }
  announceAll();
  loop();
})();
