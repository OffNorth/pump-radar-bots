// Tests du repérage des adresses : node --test extension/tests

const test = require("node:test");
const assert = require("node:assert/strict");
const { findMints, isSolanaAddress, tweetLink, cleanText } = require("../scanner.js");

const MOOSE = "6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh";
const PUMP = "EzxRgNZxfvWdaZFsAcN4bsoVTpSFneqYqDzyyVKspump";
const SIGNATURE = "27bJKmwmUTik9eMhx9Wt3KNmSTgzizK1TTYDRT854TkhvtmCwj7qZmeywuaJotg4a2yqDxqTJQRQMeqRg9UWYwLa";

test("trouve une adresse dans un tweet", () => {
  assert.deepEqual(findMints(`gm, CA: ${MOOSE} send it`), [MOOSE]);
  assert.deepEqual(findMints(`${PUMP}\n${MOOSE} ${PUMP}`), [PUMP, MOOSE]);
});

test("trouve une adresse dans un lien", () => {
  assert.deepEqual(findMints(`https://pump.fun/coin/${PUMP}`), [PUMP]);
  assert.deepEqual(findMints(`https://dexscreener.com/solana/${MOOSE}?maker=x`), [MOOSE]);
});

test("ignore ce qui ressemble à une adresse sans en être une", () => {
  assert.deepEqual(findMints(SIGNATURE), []);                                   // signature de transaction
  assert.deepEqual(findMints("supercalifragilisticexpialidociousmot"), []);     // mot long : pas 32 octets
  assert.deepEqual(findMints("0x7067c411be30c710ab2dd2be8005684646bf7777"), []); // adresse EVM
  assert.deepEqual(findMints("So11111111111111111111111111111111111111112"), []); // SOL
  assert.deepEqual(findMints(""), []);
  assert.deepEqual(findMints(null), []);
});

test("valide les adresses de 32 octets seulement", () => {
  assert.equal(isSolanaAddress(MOOSE), true);
  assert.equal(isSolanaAddress("11111111111111111111111111111111"), true);
  assert.equal(isSolanaAddress(MOOSE.slice(0, -3)), false);
  assert.equal(isSolanaAddress(MOOSE + "abc"), false);
  assert.equal(isSolanaAddress("O".repeat(40)), false);                          // O n'est pas du base58
  assert.equal(isSolanaAddress(42), false);
});

test("repère le lien du tweet", () => {
  const links = ["https://pump.fun/coin/x", "https://x.com/cupseyy/status/2106052330248446354", "https://x.com/cupseyy"];
  assert.equal(tweetLink(links), "https://x.com/cupseyy/status/2106052330248446354");
  assert.equal(tweetLink(["https://twitter.com/a/status/1"]), "https://twitter.com/a/status/1");
  assert.equal(tweetLink(["https://x.com/cupseyy", "javascript:alert(1)"]), "");
  assert.equal(tweetLink(undefined), "");
});

test("nettoie et borne le texte", () => {
  assert.equal(cleanText("  a   b \n\n  c\t d  ", 100), "a b\nc d");
  assert.equal(cleanText("x".repeat(50), 10), "x".repeat(10) + "…");
});

test("met un nom de compte sous la forme de la liste du bot", () => {
  const { handle } = require("../scanner.js");
  assert.equal(handle("@ElonMusk"), "elonmusk");
  assert.equal(handle(" realDonaldTrump "), "realdonaldtrump");
  assert.equal(handle(undefined), "");
});
