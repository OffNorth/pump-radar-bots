// Repris de l'extension Paff4 (OffNorth/Paff4, whatsapp-migration-bot/content.js), messages d'erreur en anglais.
// Script injecté dans web.whatsapp.com : actions simples et synchrones,
// pilotées pas à pas par background.js (qui gère les attentes).

const norm = (s) => (s || "").replace(/\s+/g, " ").trim().toLowerCase();

function searchBox() {
  return document.querySelector(
    '#side div[contenteditable="true"], #side input[type="text"], #side input[role="textbox"]'
  );
}

function editor() {
  const inFooter = document.querySelector('#main footer div[contenteditable="true"]');
  if (inFooter) return inFooter;
  const all = document.querySelectorAll('#main div[contenteditable="true"]');
  return all.length ? all[all.length - 1] : null;
}

function chatTitle() {
  const header = document.querySelector("#main header");
  if (!header) return null;
  const span = header.querySelector("span[title]") || header.querySelector('span[dir="auto"]');
  return ((span && (span.getAttribute("title") || span.textContent)) || header.innerText || "").trim();
}

function findInList(name) {
  const wanted = norm(name);
  for (const span of document.querySelectorAll("#pane-side span[title]")) {
    if (norm(span.getAttribute("title")) === wanted) return span;
  }
  return null;
}

function clickEl(el) {
  const target = el.closest('[role="listitem"], [role="row"], [role="gridcell"]') || el;
  for (const type of ["mousedown", "mouseup", "click"]) {
    target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window }));
  }
}

function typeInto(el, text) {
  el.focus();
  if (el.tagName === "INPUT") {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(el, text);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    return;
  }
  document.execCommand("selectAll", false);
  document.execCommand("delete", false);
  if (text) document.execCommand("insertText", false, text);
}

function sendButton() {
  const icon = document.querySelector(
    '#main footer span[data-icon="send"], #main footer span[data-icon="wds-ic-send-filled"]'
  );
  if (icon) return icon.closest("button, [role='button']") || icon;
  for (const b of document.querySelectorAll(
    "#main footer button[aria-label], #main footer [role='button'][aria-label]"
  )) {
    if (/send|envoyer/i.test(b.getAttribute("aria-label"))) return b;
  }
  return null;
}

// Tous les messages affichés dans la conversation (un élément [data-id] par message, sans les messages cités).
function messageRows() {
  return [...document.querySelectorAll("#main [data-id]")].filter(
    (el) => !(el.parentElement && el.parentElement.closest("[data-id]"))
  );
}

// Message envoyé par nous ? Page de WhatsApp du 17 décembre 2026 : plus de préfixe true_/false_ dans data-id ni de
// classe message-out ; seule la « queue » de bulle (tail-out) ou l'icône d'état d'envoi (msg-check…) le disent, et
// seulement sur certains messages. Les anciens repères sont gardés pour une page plus ancienne.
function isOutgoing(el) {
  const id = el.getAttribute("data-id") || "";
  return id.startsWith("true_") || el.classList.contains("message-out") || !!el.querySelector(
    '.message-out, [data-icon="tail-out"], [data-testid="tail-out"], [data-icon^="msg-check"], [data-icon^="msg-dblcheck"], [data-icon="msg-time"]'
  );
}

// Texte complet d'un message : le bloc data-pre-plain-text contient tous ses paragraphes (un span par paragraphe)
function messageText(row) {
  const pre = row.querySelector("[data-pre-plain-text]");
  const span = row.querySelector("span.selectable-text");
  // L'heure du message (17:47) est dans le même bloc, collée à la fin : on la retire
  return ((pre && pre.innerText) || (span && span.innerText) || "")
    .replace(/​/g, "").trim().replace(/\s*\d{1,2}:\d{2}(\s*[AP]M)?$/i, "").trim();
}

const flat = (s) => (s || "").replace(/\s+/g, " ").trim().toLowerCase();

// Aperçu des derniers messages de la conversation ouverte (structure de la page), pour régler la lecture des réponses
// quand WhatsApp change sa page. Envoyé au bot seulement quand une réponse n'a pas été trouvée.
function dump() {
  const main = document.querySelector("#main");
  if (!main) return "";
  const rows = [...main.querySelectorAll('[role="row"]')].slice(-6);
  const parts = rows.length ? rows.map((r) => r.outerHTML) : [main.innerHTML.slice(-60000)];
  return parts.join("\n<!-- ===== -->\n").slice(-150000);
}

const actions = {
  dump: () => ({ ok: true, html: dump(), rows: document.querySelectorAll('#main [role="row"]').length,
    dataIds: [...document.querySelectorAll("#main [data-id]")].slice(-8).map((e) => e.getAttribute("data-id")) }),

  ping: () => ({ ok: true, ready: !!document.querySelector("#side, #pane-side") }),

  currentChat: () => ({ ok: true, title: chatTitle() }),

  openChat: ({ name }) => {
    const hit = findInList(name);
    if (hit) {
      clickEl(hit);
      return { ok: true, step: "clicked" };
    }
    const box = searchBox();
    if (!box) return { ok: false, error: "search box not found" };
    typeInto(box, name);
    return { ok: true, step: "searching" };
  },

  clickResult: ({ name }) => {
    const hit = findInList(name);
    if (!hit) return { ok: false };
    clickEl(hit);
    return { ok: true };
  },

  compose: ({ text }) => {
    const ed = editor();
    if (!ed) return { ok: false, error: "message box not found" };
    typeInto(ed, text);
    return { ok: true };
  },

  composerText: () => {
    const ed = editor();
    return { ok: !!ed, text: ed ? ed.innerText.replace(/\u200b/g, "").trim() : null };
  },

  // Identifiants de TOUS les messages affichés avant l'envoi : tout message apparu ensuite est nouveau
  incomingIds: () => ({ ok: true, ids: messageRows().map((r) => r.getAttribute("data-id")) }),

  // Messages apparus depuis l'envoi qui ne sont ni à nous ni la question elle-même : la réponse de l'agent
  incoming: ({ exclude, sent }) => {
    const skip = new Set(exclude || []);
    const head = flat(sent).slice(0, 40);
    const messages = messageRows()
      .filter((r) => !skip.has(r.getAttribute("data-id")) && !isOutgoing(r))
      .map((r) => ({ id: r.getAttribute("data-id"), text: messageText(r) }))
      .filter((m) => m.text && !(head && flat(m.text).startsWith(head)));
    return { ok: true, messages };
  },

  send: () => {
    const btn = sendButton();
    if (btn) {
      clickEl(btn);
      return { ok: true, via: "button" };
    }
    const ed = editor();
    if (!ed) return { ok: false, error: "send button not found" };
    ed.focus();
    for (const type of ["keydown", "keypress", "keyup"]) {
      ed.dispatchEvent(new KeyboardEvent(type, {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true,
      }));
    }
    return { ok: true, via: "enter" };
  },
};

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  const fn = msg && actions[msg.a];
  if (!fn) return;
  try {
    reply(fn(msg));
  } catch (e) {
    reply({ ok: false, error: String(e && e.message ? e.message : e) });
  }
});
