// Repérage des adresses de tokens Solana dans un texte ou un lien.
// Logique pure, sans accès à la page : utilisée par content.js et testée à part avec Node.

(function (root) {
  "use strict";

  const ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
  // Une suite de 32 à 44 caractères base58, qui n'est pas un morceau d'une suite plus longue
  // (une signature de transaction en fait 87 ou 88)
  const CANDIDATE = /(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])/g;
  // Adresses qui ne sont jamais le token d'un call : SOL, USDC, USDT, programmes système
  const IGNORED = new Set([
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    "11111111111111111111111111111111",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
  ]);

  // Nombre d'octets que représente un texte base58, ou -1 s'il n'en est pas un
  function base58Length(text) {
    let value = 0n;
    for (const char of text) {
      const digit = ALPHABET.indexOf(char);
      if (digit < 0) return -1;
      value = value * 58n + BigInt(digit);
    }
    let bytes = 0;
    while (value > 0n) {
      value >>= 8n;
      bytes += 1;
    }
    // Chaque « 1 » en tête vaut un octet nul
    for (const char of text) {
      if (char !== "1") break;
      bytes += 1;
    }
    return bytes;
  }

  // Une adresse Solana est une clé de 32 octets : écarte les mots et identifiants qui y ressemblent
  function isSolanaAddress(text) {
    return typeof text === "string" && text.length >= 32 && text.length <= 44 && base58Length(text) === 32;
  }

  // Les adresses plausibles d'un texte (ou d'un lien), sans doublon, dans l'ordre d'apparition
  function findMints(text) {
    const found = [];
    for (const match of String(text || "").matchAll(CANDIDATE)) {
      const candidate = match[0];
      if (!IGNORED.has(candidate) && !found.includes(candidate) && isSolanaAddress(candidate)) found.push(candidate);
    }
    return found;
  }

  // Lien vers un tweet dans une liste de liens, s'il y en a un
  function tweetLink(links) {
    return (links || []).find((href) => /^https:\/\/(x|twitter)\.com\/[^/]+\/status\/\d+/.test(href)) || "";
  }

  function cleanText(text, limit) {
    const clean = String(text || "").replace(/[ \t ]+/g, " ").replace(/\s*\n\s*/g, "\n").trim();
    return clean.length > limit ? clean.slice(0, limit).trimEnd() + "…" : clean;
  }

  // Nom de compte sans @, en minuscules : la forme sous laquelle le bot tient sa liste de comptes
  function handle(author) {
    return String(author || "").trim().replace(/^@/, "").toLowerCase();
  }

  const api = { findMints, isSolanaAddress, base58Length, tweetLink, cleanText, handle };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.CallsScanner = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
