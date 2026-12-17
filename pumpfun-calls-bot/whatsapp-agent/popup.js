// Fenêtre de l'extension : réglages, état, dernières réponses de l'agent.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const clock = (t) => (t ? new Date(t).toLocaleTimeString("en-GB") : "—");

function mark(el, text, good) {
  el.textContent = text;
  el.className = good === undefined ? "dim" : good ? "good" : "bad";
}

async function load() {
  const { settings = {} } = await chrome.storage.local.get("settings");
  const s = { ...DEFAULTS, ...settings };
  $("enabled").checked = s.enabled;
  $("contact").value = s.contact;
  $("intervalSec").value = s.intervalSec;
  $("replyTimeoutSec").value = s.replyTimeoutSec;
  render();
}

async function render() {
  const { status = {}, history = [] } = await chrome.storage.local.get(["status", "history"]);
  const botText = { ok: status.telegram === false ? "running (console mode)" : "running", "agent off": "[agent] disabled",
    unreachable: "not running", paused: "paused here" }[status.bot] || "…";
  mark($("bot"), botText, status.bot ? status.bot === "ok" : undefined);
  mark($("whatsapp"), status.whatsapp ? "open" : status.whatsapp === false ? "closed" : "…", status.whatsapp);
  $("waiting").textContent = status.waiting ?? 0;
  $("current").textContent = status.current || "—";
  $("error").textContent = status.lastError ? "⚠️ " + status.lastError : "";
  $("history").innerHTML = history
    .map((h) => {
      const name = h.symbol ? "$" + h.symbol : (h.mint || "").slice(0, 6);
      const body = h.reply ? `<br>🤖 ${esc(h.reply.slice(0, 300))}` : "";
      const error = h.error ? ` <span class="bad">(${esc(h.error)})</span>` : "";
      return `<li>${h.ok ? "✅" : "❌"} ${clock(h.at)} ${esc(name)}${error}${body}</li>`;
    })
    .join("");
}

$("save").onclick = async () => {
  const settings = {
    enabled: $("enabled").checked,
    contact: $("contact").value.trim(),
    intervalSec: Math.max(10, Number($("intervalSec").value) || DEFAULTS.intervalSec),
    replyTimeoutSec: Math.min(300, Math.max(10, Number($("replyTimeoutSec").value) || DEFAULTS.replyTimeoutSec)),
  };
  await chrome.storage.local.set({ settings });
  $("save").textContent = "Saved ✓";
  setTimeout(() => ($("save").textContent = "Save"), 1200);
};

$("test").onclick = async () => {
  $("test").disabled = true;
  $("test").textContent = "Waiting for the agent…";
  const r = await chrome.runtime.sendMessage({ a: "test" });
  $("test").disabled = false;
  $("test").textContent = r && r.ok ? (r.reply ? "Answer received ✓ (see below)" : "No answer from the agent") : "Error: " + ((r && r.error) || "?");
  setTimeout(() => ($("test").textContent = "Ask a test question (nothing is posted)"), 5000);
};

chrome.storage.onChanged.addListener(render);
load();
