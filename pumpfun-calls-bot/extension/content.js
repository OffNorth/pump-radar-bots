// Lit la page dans le navigateur de l'utilisateur et signale au bot local ce qui y apparaît :
// - chaque nouveau message du fil J7Tracker (le bot ne garde que ceux des comptes choisis) ;
// - chaque adresse de token, avec le texte qui l'entoure.
// Rien n'est cliqué, rempli ni modifié sur la page.

(() => {
  "use strict";

  const { findMints, tweetLink, cleanText } = globalThis.CallsScanner;

  // Ce qui est déjà affiché quand la page s'ouvre n'est pas nouveau : rien n'est envoyé pendant ce délai
  const WARMUP_MS = 8000;
  // Autant d'adresses d'un coup, c'est une liste qui s'affiche (changement d'écran), pas un nouveau message
  const BULK_LIMIT = 5;
  const DEBOUNCE_MS = 200;
  const CONTEXT_MAX_CHARS = 1200;
  const LINKS_MAX = 8;
  const SEEN_TWEETS_MAX = 4000;
  // Le code et les données techniques d'une page contiennent des adresses qui ne sont pas affichées
  const NOT_DISPLAYED = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "TEXTAREA"]);

  const seenMints = new Set();
  const seenTweets = new Set();
  const pending = new Set();
  const startedAt = Date.now();
  let enabled = true;
  let timer = null;
  let alive = true;   // faux quand l'extension a été rechargée : ce script n'a plus de bot à qui parler

  function send(message) {
    if (!alive) return;
    try {
      chrome.runtime.sendMessage(message, () => void chrome.runtime.lastError);
    } catch (error) {
      alive = false;
      observer.disconnect();
    }
  }

  // Un élément d'une liste : il a au moins un voisin fait comme lui (les autres messages du fil)
  function isListItem(block) {
    for (const sibling of block.parentElement.children) {
      if (sibling !== block && sibling.tagName === block.tagName && sibling.className === block.className) return true;
    }
    return false;
  }

  // Le bloc qui entoure une adresse : le message entier, sans déborder sur ses voisins. C'est le plus
  // haut ancêtre qui soit un élément de liste (un tweet parmi les tweets, pas un paragraphe parmi les
  // paragraphes d'un tweet) ; à défaut, le plus grand bloc qui garde la taille d'un message.
  function contextOf(element) {
    let block = element;
    let item = null;
    for (let node = element; node && node !== document.body; node = node.parentElement) {
      if ((node.innerText || "").length > CONTEXT_MAX_CHARS) break;
      block = node;
      if (isListItem(node)) item = node;
    }
    block = item || block;
    const links = [...new Set([...block.querySelectorAll("a[href]")].map((a) => a.href))]
      .filter((href) => href.startsWith("http"))
      .slice(0, LINKS_MAX);
    return { text: cleanText(block.innerText || block.textContent, CONTEXT_MAX_CHARS), links };
  }

  // Sur J7Tracker, chaque message est une carte dont la structure est connue (relevée sur une page
  // enregistrée le 3 octobre 2026) : on y lit l'auteur, son nombre d'abonnés, le lien du message et
  // le texte seul, sans les boutons. Rend null ailleurs, ou si J7 change sa page.
  function readCard(card) {
    const pick = (selector) => {
      const node = card.querySelector(selector);
      return node ? (node.innerText || node.textContent || "").trim() : "";
    };
    const author = pick(".author-handle-line .username");
    if (!author) return null;
    const badge = card.querySelector(".follower-count-badge");
    const followers = parseInt(((badge && badge.getAttribute("title")) || "").replace(/\D/g, ""), 10);
    const status = card.querySelector("a.context-link[href]") || card.querySelector("a.mlw-bb-view[href]");
    const body = card.querySelector(".tweet-content-wrapper") || card;
    const holder = card.closest("[data-tweet-id]");
    const text = cleanText(pick(".tweet-content") || body.innerText, CONTEXT_MAX_CHARS);
    const links = [...new Set([...body.querySelectorAll("a.tweet-link[href]")].map((a) => a.href))].slice(0, LINKS_MAX);
    return {
      id: (holder && holder.getAttribute("data-tweet-id")) || "",
      author,
      name: pick(".author-name-line .name"),
      followers: Number.isFinite(followers) ? followers : null,
      kind: pick(".context-verb"),
      tweet: status ? status.href : "",
      text,
      links,
      mints: findMints(text + " " + links.join(" ")).slice(0, 3),
    };
  }

  function cardsUnder(element) {
    const cards = [...element.querySelectorAll(".tweet-card")];
    if (element.matches(".tweet-card")) cards.push(element);
    return cards;
  }

  function tweetKey(tweet) {
    return tweet.id || tweet.tweet || tweet.author + "|" + tweet.text.slice(0, 80);
  }

  // Adresses présentes sous un élément : dans son texte, et dans les liens (pump.fun/coin/…, dexscreener…)
  function mintsUnder(element) {
    const found = new Map();
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeValue.length < 32 || !node.parentElement || NOT_DISPLAYED.has(node.parentElement.tagName)) continue;
      for (const mint of findMints(node.nodeValue)) if (!found.has(mint)) found.set(mint, node.parentElement);
    }
    const anchors = element.matches("a[href]") ? [element] : [];
    for (const anchor of [...anchors, ...element.querySelectorAll("a[href]")]) {
      for (const mint of findMints(anchor.getAttribute("href"))) if (!found.has(mint)) found.set(mint, anchor);
    }
    return found;
  }

  const page = () => ({ page: location.href.split("#")[0].split("?")[0], host: location.hostname });

  // Nouveaux messages du fil : chacun n'est signalé qu'une fois
  function flushTweets(elements, live) {
    let fresh = 0;
    for (const element of elements) {
      for (const card of cardsUnder(element)) {
        const tweet = readCard(card);
        if (!tweet) continue;
        const key = tweetKey(tweet);
        if (seenTweets.has(key)) continue;
        seenTweets.add(key);
        fresh += 1;
        if (live) send({ type: "tweet", payload: { ...tweet, ...page() } });
      }
    }
    if (seenTweets.size > SEEN_TWEETS_MAX) {
      // Le fil n'affiche que les derniers messages : les plus anciens identifiants ne reviendront pas
      for (const key of [...seenTweets].slice(0, SEEN_TWEETS_MAX / 2)) seenTweets.delete(key);
    }
    return fresh;
  }

  // Nouvelles adresses de tokens
  function flushMints(elements, live) {
    const fresh = new Map();
    for (const element of elements) {
      for (const [mint, holder] of mintsUnder(element)) {
        if (!seenMints.has(mint) && !fresh.has(mint)) fresh.set(mint, holder);
      }
    }
    for (const mint of fresh.keys()) seenMints.add(mint);
    if (!live || fresh.size > BULK_LIMIT) return;
    for (const [mint, holder] of fresh) {
      const card = holder.closest(".tweet-card");
      const tweet = card ? readCard(card) : null;
      const context = tweet || contextOf(holder);
      send({
        type: "signal",
        payload: {
          mint,
          text: context.text,
          links: context.links,
          tweet: tweet ? tweet.tweet : tweetLink(context.links),
          author: tweet ? tweet.author : "",
          name: tweet ? tweet.name : "",
          followers: tweet ? tweet.followers : null,
          kind: tweet ? tweet.kind : "",
          ...page(),
        },
      });
    }
  }

  function flush() {
    timer = null;
    const elements = [...pending].filter((element) => element.isConnected);
    pending.clear();
    const live = enabled && Date.now() - startedAt >= WARMUP_MS;
    const tweets = flushTweets(elements, live);
    flushMints(elements, live);
    if (tweets) send({ type: "scanned", count: tweets });
  }

  function queue(node) {
    const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    if (!element || NOT_DISPLAYED.has(element.tagName)) return;
    pending.add(element);
    if (timer === null) timer = setTimeout(flush, DEBOUNCE_MS);
  }

  const observer = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      if (mutation.type === "characterData") queue(mutation.target);
      for (const node of mutation.addedNodes) queue(node);
    }
  });

  // Aperçu de la page pour régler l'extension : la structure et le texte, sans scripts ni champs saisis
  function snapshot() {
    const copy = document.documentElement.cloneNode(true);
    copy.querySelectorAll("script, style, link, noscript, iframe, svg, canvas, video, img").forEach((n) => n.remove());
    copy.querySelectorAll("input, textarea").forEach((n) => { n.removeAttribute("value"); n.textContent = ""; });
    return { url: location.href.split("?")[0], title: document.title, html: copy.outerHTML.slice(0, 600000) };
  }

  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (message && message.type === "snapshot") respond(snapshot());
  });
  chrome.storage.local.get({ enabled: true }, (stored) => { enabled = stored.enabled; });
  chrome.storage.onChanged.addListener((changes) => {
    if (changes.enabled) enabled = Boolean(changes.enabled.newValue);
  });

  // Inventaire de départ : tout ce qui est déjà là est noté comme vu
  flushTweets([document.body], false);
  flushMints([document.body], false);
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
})();
