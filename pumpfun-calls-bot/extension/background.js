// Fait le lien entre la page lue (content.js) et le bot qui tourne sur ce PC.
// Les envois partent d'ici, et seulement vers 127.0.0.1 : rien ne sort de l'ordinateur.
// C'est le bot qui dit quels comptes l'intéressent : le fil de J7Tracker débite deux messages
// par seconde, et seuls ceux de ces comptes lui sont transmis.

importScripts("scanner.js");

const BOT = "http://127.0.0.1:8790";
const RECENT_MAX = 12;
const SETTINGS_TTL_MS = 60000;

let settings = null;   // { authors: Set, relayTokens: bool, at: ms }

async function loadSettings() {
  if (settings && Date.now() - settings.at < SETTINGS_TTL_MS) return settings;
  try {
    const status = await (await fetch(BOT + "/status")).json();
    settings = { authors: new Set(status.authors || []), relayTokens: Boolean(status.relay_tokens), at: Date.now() };
    await update((state) => { state.error = ""; });
  } catch (error) {
    // Bot arrêté : on garde les derniers réglages connus, et rien ne part tant qu'il n'y en a pas
    await update((state) => { state.error = "Bot injoignable : lance start.bat dans le dossier du bot."; });
    if (settings) settings.at = Date.now() - SETTINGS_TTL_MS + 5000;
  }
  return settings;
}

async function post(path, body) {
  const response = await fetch(BOT + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return response.json();
}

async function update(change) {
  const state = await chrome.storage.local.get({ scanned: 0, sent: 0, relayed: 0, recent: [], error: "" });
  change(state);
  await chrome.storage.local.set(state);
}

async function forward(path, payload, label) {
  let outcome;
  try {
    outcome = await post(path, payload);
  } catch (error) {
    await update((state) => { state.error = "Bot injoignable : lance start.bat dans le dossier du bot."; });
    return;
  }
  await update((state) => {
    state.error = "";
    state.sent += 1;
    if (outcome.result === "relaye") state.relayed += 1;
    state.recent.unshift({
      label,
      at: Date.now(),
      result: outcome.result || "erreur",
      detail: outcome.reason || outcome.error || "",
    });
    state.recent = state.recent.slice(0, RECENT_MAX);
  });
}

async function onTweet(payload) {
  const current = await loadSettings();
  if (!current || !current.authors.has(CallsScanner.handle(payload.author))) return;
  await forward("/tweet", payload, payload.author);
}

async function onSignal(payload) {
  const current = await loadSettings();
  if (!current || !current.relayTokens) return;
  await forward("/signal", payload, payload.mint.slice(0, 4) + "…" + payload.mint.slice(-4));
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (!message) return false;
  if (message.type === "tweet") {
    onTweet(message.payload);
  } else if (message.type === "signal") {
    onSignal(message.payload);
  } else if (message.type === "scanned" && message.count) {
    update((state) => { state.scanned += message.count; });
  } else if (message.type === "save-snapshot") {
    post("/snapshot", message.payload).then(respond, (error) => respond({ ok: false, error: String(error) }));
    return true;   // réponse différée
  }
  return false;
});
