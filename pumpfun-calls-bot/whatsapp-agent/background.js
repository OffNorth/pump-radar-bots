// Pose à l'agent IA sur WhatsApp Web les calls relayés par le bot des calls, et rend ses réponses au bot.
//
// Le bot (callsbot/agent.py) tient la file : cette extension vient chercher une question (GET /agent/next),
// la tape dans la conversation de l'agent, attend sa réponse et la rend (POST /agent/reply). C'est le bot qui
// publie la réponse dans le channel : le token Telegram n'est jamais dans l'extension.
// La partie WhatsApp (sendToWhatsApp, waitReply, content.js) est reprise de Paff4 (OffNorth/Paff4).

importScripts("defaults.js");

const POLL_MS = 3000; // l'extension demande au bot s'il a une question toutes les 3 s (requête locale, sans coût)
const REPLY_SETTLE_MS = 6000; // la réponse est complète quand rien ne change pendant 6 s (plusieurs messages possibles)

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const store = chrome.storage.local;

async function getSettings() {
  const { settings = {} } = await store.get("settings");
  return { ...DEFAULTS, ...settings };
}

async function setStatus(patch) {
  const { status = {} } = await store.get("status");
  await store.set({ status: { ...status, ...patch, updatedAt: Date.now() } });
}

async function addHistory(entry) {
  const { history = [] } = await store.get("history");
  history.unshift({ at: Date.now(), ...entry });
  await store.set({ history: history.slice(0, 20) });
}

// ---------- dialogue avec le bot (127.0.0.1) ----------
async function bot(path, body) {
  const r = await fetch(BOT + path, body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {});
  return r.json();
}

// ---------- boucle ----------
// Chrome arrête un service worker inactif après 30 s : la boucle (et l'alarme de secours) le tiennent éveillé
let busy = false;
let lastSendAt = 0;

async function tick() {
  if (busy) return;
  busy = true;
  try {
    const s = await getSettings();
    if (!s.enabled) return setStatus({ bot: "paused", lastError: null });
    if (!s.contact) return setStatus({ lastError: "No agent contact set: open the extension window" });
    // WhatsApp d'abord : sans onglet ouvert, on ne prend pas de question (elle serait perdue)
    const tabs = await chrome.tabs.query({ url: "https://web.whatsapp.com/*" });
    if (!tabs.length) return setStatus({ whatsapp: false, lastError: "WhatsApp Web tab is closed: open web.whatsapp.com" });
    await setStatus({ whatsapp: true });
    if (Date.now() - lastSendAt < s.intervalSec * 1000) return;

    let next;
    try {
      next = await bot("/agent/next");
    } catch (err) {
      // La raison exacte (connexion refusée, réponse illisible…) aide à savoir si le bot est arrêté ou si Chrome bloque
      return setStatus({
        bot: "unreachable",
        lastError: `Calls bot not reachable on this PC (127.0.0.1:8790): ${String(err && err.message ? err.message : err)}`,
      });
    }
    // Chaque relevé réussi efface l'erreur précédente : sinon un ancien « bot arrêté » restait affiché après son retour
    await setStatus({
      bot: next.enabled ? "ok" : "agent off", waiting: next.waiting ?? 0, telegram: next.telegram,
      lastError: next.enabled ? null : "[agent] is disabled in the calls bot's config.toml",
    });
    if (!next.enabled) return;
    if (!next.job) return;
    await handle(tabs[0].id, s, next.job);
  } catch (err) {
    await setStatus({ lastError: String(err.message || err) });
  } finally {
    busy = false;
  }
}

async function handle(tabId, s, job) {
  lastSendAt = Date.now();
  await setStatus({ current: job.symbol ? "$" + job.symbol : job.mint.slice(0, 6) });
  let reply = null;
  try {
    const before = await sendToWhatsApp(tabId, s.contact, job.text);
    reply = await waitReply(tabId, before, s.replyTimeoutSec, job.text);
  } catch (err) {
    const error = String(err.message || err);
    await bot("/agent/fail", { id: job.id, error }).catch(() => {});
    await addHistory({ symbol: job.symbol, mint: job.mint, ok: false, error });
    return setStatus({ current: null, lastError: error });
  }
  if (!reply) {
    await bot("/agent/fail", { id: job.id, error: "no answer from the agent" }).catch(() => {});
    // Aperçu de la conversation pour régler la lecture : enregistré par le bot dans data/extension-apercu.html (ce PC)
    const d = await cs(tabId, { a: "dump" });
    if (d?.html) {
      const note = `rows=${d.rows} data-ids=${JSON.stringify(d.dataIds)}`;
      await bot("/snapshot", { url: "whatsapp-agent " + note, title: "no answer found", html: d.html }).catch(() => {});
    }
    await addHistory({ symbol: job.symbol, mint: job.mint, ok: false, error: "no answer" });
    return setStatus({ current: null });
  }
  let result = null;
  try {
    result = await bot("/agent/reply", { id: job.id, reply });
  } catch {
    result = { ok: false, reason: "calls bot unreachable" };
  }
  await addHistory({ symbol: job.symbol, mint: job.mint, ok: !!result.ok && result.result !== "ignore", reply, error: result.reason });
  await setStatus({ current: null, lastError: result.ok ? null : result.reason });
}

setInterval(tick, POLL_MS);
chrome.alarms.create("tick", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener(tick);
chrome.runtime.onStartup.addListener(tick);
chrome.runtime.onInstalled.addListener(tick);

// ---------- pilotage de WhatsApp Web (repris de Paff4) ----------
async function cs(tabId, msg) {
  try {
    return await chrome.tabs.sendMessage(tabId, msg);
  } catch {
    return null; // script pas (encore) injecté
  }
}

async function waitFor(fn, timeoutMs, stepMs = 500) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await fn()) return true;
    await sleep(stepMs);
  }
  return false;
}

const norm = (s) => (s || "").replace(/\s+/g, " ").trim().toLowerCase();
const sameChat = (title, name) => !!title && (norm(title) === norm(name) || norm(title).includes(norm(name)));

async function sendToWhatsApp(tabId, contact, text) {
  const phone = contact.replace(/[\s\-().]/g, "");
  if (/^\+?\d{6,}$/.test(phone)) return sendByPhone(tabId, phone.replace("+", ""), text);
  return sendByName(tabId, contact, text);
}

async function sendByName(tabId, name, text) {
  const ready = await waitFor(async () => (await cs(tabId, { a: "ping" }))?.ready, 30000);
  if (!ready) throw new Error("WhatsApp Web not ready (are you logged in?)");

  const cur = await cs(tabId, { a: "currentChat" });
  if (!sameChat(cur?.title, name)) {
    const r = await cs(tabId, { a: "openChat", name });
    if (!r?.ok) throw new Error(r?.error || "could not open the conversation");
    const opened = await waitFor(async () => {
      const c = await cs(tabId, { a: "currentChat" });
      if (sameChat(c?.title, name)) return true;
      await cs(tabId, { a: "clickResult", name });
      return false;
    }, 15000, 1000);
    if (!opened) throw new Error(`Conversation "${name}" not found`);
  }
  return typeAndSend(tabId, text, true);
}

async function sendByPhone(tabId, digits, text) {
  // Une fois la conversation ouverte, on garde la page : rechargée à chaque question, elle perdrait la réponse précédente
  const cur = await cs(tabId, { a: "currentChat" });
  const tab = await chrome.tabs.get(tabId);
  if (!(cur?.title && tab.url && tab.url.includes(`phone=${digits}`))) {
    await chrome.tabs.update(tabId, { url: `https://web.whatsapp.com/send?phone=${digits}` });
    await sleep(3000);
    const opened = await waitFor(async () => (await cs(tabId, { a: "composerText" }))?.ok, 45000, 1000);
    if (!opened) throw new Error("Invalid number or WhatsApp Web not loaded");
  }
  return typeAndSend(tabId, text, true);
}

async function typeAndSend(tabId, text, type) {
  if (type) {
    const r = await cs(tabId, { a: "compose", text });
    if (!r?.ok) throw new Error(r?.error || "message box not found");
    await sleep(700);
  }
  const head = text.slice(0, 15);
  const typed = await waitFor(async () => (await cs(tabId, { a: "composerText" }))?.text?.includes(head), 5000);
  if (!typed) throw new Error("The text could not be typed");

  // Messages reçus déjà affichés : tout ce qui arrive ensuite est la réponse de l'agent
  const before = (await cs(tabId, { a: "incomingIds" }))?.ids || [];
  const sent = await cs(tabId, { a: "send" });
  if (!sent?.ok) throw new Error(sent?.error || "could not send");
  const gone = await waitFor(async () => (await cs(tabId, { a: "composerText" }))?.text === "", 8000);
  if (!gone) throw new Error("The message was not sent");
  return before;
}

async function waitReply(tabId, before, timeoutSec, sent) {
  const end = Date.now() + timeoutSec * 1000;
  let last = "";
  let stableSince = 0;
  while (Date.now() < end) {
    const r = await cs(tabId, { a: "incoming", exclude: before, sent });
    const text = ((r && r.messages) || []).map((m) => m.text).filter(Boolean).join("\n\n");
    if (text) {
      if (text !== last) {
        last = text;
        stableSince = Date.now();
      } else if (Date.now() - stableSince >= REPLY_SETTLE_MS) {
        return text;
      }
    }
    await sleep(1000);
  }
  return last || null;
}

// ---------- essai depuis la fenêtre : pose une question à l'agent, montre sa réponse, ne publie RIEN ----------
chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg?.a !== "test") return;
  (async () => {
    if (busy) throw new Error("A call is being asked right now, try again in a minute");
    busy = true;
    try {
      const s = await getSettings();
      if (!s.contact) throw new Error("No agent contact set");
      const tabs = await chrome.tabs.query({ url: "https://web.whatsapp.com/*" });
      if (!tabs.length) throw new Error("WhatsApp Web tab is closed");
      const question = msg.text || "Test from Pump Radar: reply OK";
      const before = await sendToWhatsApp(tabs[0].id, s.contact, question);
      const answer = await waitReply(tabs[0].id, before, s.replyTimeoutSec, question);
      await addHistory({ symbol: "TEST", ok: !!answer, reply: answer, error: answer ? null : "no answer" });
      return { ok: true, reply: answer };
    } finally {
      busy = false;
    }
  })()
    .then(reply)
    .catch((e) => reply({ ok: false, error: String(e.message || e) }));
  return true;
});
