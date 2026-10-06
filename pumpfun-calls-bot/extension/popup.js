// Fenêtre de l'extension : état du bot, compteurs, derniers envois.

const BOT = "http://127.0.0.1:8790";
const RESULTS = { relaye: "relayed", affiche: "shown by the bot", ignore: "ignored" };
const $ = (id) => document.getElementById(id);

async function refresh() {
  const state = await chrome.storage.local.get({ enabled: true, scanned: 0, sent: 0, relayed: 0, recent: [] });
  $("enabled").checked = state.enabled;
  $("scanned").textContent = state.scanned;
  $("sent").textContent = state.sent;
  $("relayed").textContent = state.relayed;
  $("recent").replaceChildren(...state.recent.map((item) => {
    const line = document.createElement("li");
    const what = document.createElement("span");
    const result = document.createElement("span");
    const label = RESULTS[item.result] || item.result;
    what.textContent = item.label || "?";
    result.textContent = item.result === "ignore" && item.detail ? label + ": " + item.detail : label;
    result.title = result.textContent;
    result.className = item.result === "ignore" ? "dim" : "good";
    line.append(what, result);
    return line;
  }));
  if (!state.recent.length) {
    const empty = document.createElement("li");
    empty.className = "dim";
    empty.textContent = "Nothing yet.";
    $("recent").replaceChildren(empty);
  }
}

async function checkBot() {
  try {
    const status = await (await fetch(BOT + "/status")).json();
    $("bot").textContent = status.telegram ? "running, sending to Telegram" : "running, display only";
    $("bot").className = "good";
    $("accounts").textContent = (status.authors || []).length + " accounts followed";
  } catch (error) {
    $("bot").textContent = "unreachable (run start.bat)";
    $("bot").className = "bad";
    $("accounts").textContent = "";
  }
}

$("enabled").addEventListener("change", (event) => chrome.storage.local.set({ enabled: event.target.checked }));

$("snapshot").addEventListener("click", async () => {
  const note = $("note");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  chrome.tabs.sendMessage(tab.id, { type: "snapshot" }, (page) => {
    if (chrome.runtime.lastError || !page) {
      note.textContent = "Show the J7Tracker tab first (reload it if the extension was just installed).";
      note.className = "bad";
      return;
    }
    chrome.runtime.sendMessage({ type: "save-snapshot", payload: page }, (saved) => {
      const ok = saved && saved.ok;
      note.textContent = ok ? "Snapshot saved: " + saved.file : "Snapshot not saved: is the bot running?";
      note.className = ok ? "good" : "bad";
    });
  });
});

chrome.storage.onChanged.addListener(refresh);
refresh();
checkBot();
