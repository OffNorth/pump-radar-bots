import unittest
from dataclasses import replace

from callsbot.config import Link, Selection
from callsbot.message import (
    clean_thesis, fmt_age, fmt_count, fmt_multiple, fmt_usd, format_call, format_change, format_milestone, format_selection,
    x2_dip_text, x2_time_text,
)
from callsbot.prices import prices_from_pairs
from callsbot.pumpfun import Callout, parse_caller, parse_feed_item, parse_stats
from callsbot.selection import judge
from callsbot.store import ADDED, REMOVED, CallerRow, TrackedCall
from callsbot.tokens import TokenInfo, from_dexscreener, from_jupiter

WALLET = "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP"
MINT = "6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh"
LINKS = [Link("pump.fun", "https://pump.fun/coin/{mint}")]
NOW = 1_790_958_000.0

# Carte réelle du flux des nouveaux calls (2 octobre 2026), champs inutiles retirés
FEED_ITEM = {
    "coinMint": MINT,
    "coinName": "Justice For The Troy Moose",
    "symbol": "Moose",
    "marketCap": 84006.4,
    "chain": "solana",
    "position": {
        "userId": "fe663bab-febd-42a4-8342-1c666b75409f",
        "userName": "cupsey",
        "walletAddress": WALLET,
        "totalCallouts": 143,
        "costBasisUsd": 2511.7,
        "callout": {
            "calloutId": "abaa575a-127b-4c48-9ae5-0c84443a0b59",
            "calledOutAtMcap": 81195,
            "calloutPrice": 0.0000834766009952,
            "calloutTimestamp": "2026-10-02T16:18:38.940Z",
            "thesis": "New viral animal story with news articles and Twitter trending. Pnut narrative",
            "mediaUrl": None,
        },
    },
}

# Ligne réelle du classement, et statistiques réelles du même compte
RANKING_ENTRY = {
    "rank": 1, "userId": "fe663bab-febd-42a4-8342-1c666b75409f", "username": "cupsey",
    "wallets": [WALLET], "walletAddress": WALLET, "totalPaidUsdc": 56924.900422, "payoutCount": 7,
}
STATS = {
    "daily": {"totalCallouts": 5, "calloutsWithMultiple": 5, "twoXPercent": 60, "averageMultiple": 3.48, "medianMultiple": 3.44},
    "weekly": {"totalCallouts": 22, "calloutsWithMultiple": 22, "twoXPercent": 81.81818181818183, "averageMultiple": 8.29, "medianMultiple": 4.27},
}


class ParseTest(unittest.TestCase):
    def test_parse_feed_item(self):
        callout = parse_feed_item(FEED_ITEM)
        self.assertEqual(callout.id, "abaa575a-127b-4c48-9ae5-0c84443a0b59")
        self.assertEqual(callout.mint, MINT)
        self.assertEqual(callout.wallet, WALLET)
        self.assertEqual(callout.user_id, "fe663bab-febd-42a4-8342-1c666b75409f")
        self.assertEqual(callout.user_name, "cupsey")
        self.assertEqual(callout.symbol, "Moose")
        self.assertAlmostEqual(callout.created_ts, 1790957918.94)
        self.assertEqual(callout.mcap_usd, 81195.0)
        self.assertAlmostEqual(callout.price_usd, 0.0000834766009952)

    def test_incomplete_feed_item_ignored(self):
        self.assertIsNone(parse_feed_item({"coinMint": MINT, "position": None}))
        self.assertIsNone(parse_feed_item({"coinMint": MINT, "position": {"callout": {"calloutId": "x"}}}))
        self.assertIsNone(parse_feed_item("pas un objet"))

    def test_parse_caller(self):
        caller = parse_caller(RANKING_ENTRY)
        self.assertEqual((caller.name, caller.wallet, caller.rank), ("cupsey", WALLET, 1))
        self.assertAlmostEqual(caller.paid_usd, 56924.900422)
        self.assertIsNone(parse_caller({"rank": 3, "userId": "x", "walletAddress": None}))

    def test_parse_stats(self):
        stats = parse_stats(STATS, "weekly")
        self.assertEqual(stats.calls, 22)
        self.assertAlmostEqual(stats.x2_pct, 81.818, places=2)
        self.assertIsNone(parse_stats(STATS, "monthly"))
        self.assertIsNone(parse_stats({}, "weekly"))

    def test_from_jupiter(self):
        info = from_jupiter({
            "name": "Justice For The Troy Moose", "symbol": "Moose", "mcap": 84006.4, "usdPrice": 8.6e-05,
            "liquidity": 12730.9, "holderCount": 1362, "launchpad": "pump.fun",
            "graduatedAt": "2026-10-02T16:07:04Z", "firstPool": {"createdAt": "2026-10-02T16:02:58Z"},
        })
        self.assertEqual(info.symbol, "Moose")
        self.assertEqual(info.holders, 1362)
        self.assertTrue(info.graduated)
        self.assertAlmostEqual(info.created_ts, 1790956978.0)

    def test_from_jupiter_on_curve(self):
        info = from_jupiter({"symbol": "X", "launchpad": "pump.fun"})
        self.assertIs(info.graduated, False)
        self.assertIsNone(from_jupiter({"symbol": "X"}).graduated)

    def test_from_dexscreener_picks_most_liquid_pair(self):
        info = from_dexscreener([
            {"chainId": "solana", "baseToken": {"symbol": "A"}, "liquidity": {"usd": 10}},
            {"chainId": "solana", "baseToken": {"symbol": "B"}, "liquidity": {"usd": 5000}},
        ])
        self.assertEqual(info.symbol, "B")
        self.assertIsNone(from_dexscreener([]))

    def test_prices_take_the_most_liquid_pair(self):
        pairs = [
            {"baseToken": {"address": "A"}, "priceUsd": "0.5", "liquidity": {"usd": 100}},
            {"baseToken": {"address": "A"}, "priceUsd": "0.4", "liquidity": {"usd": 9000}},
            {"baseToken": {"address": "B"}, "priceUsd": "2"},
            {"baseToken": {"address": "C"}, "priceUsd": None},
            "pas un objet",
        ]
        self.assertEqual(prices_from_pairs(pairs), {"A": 0.4, "B": 2.0})


class JudgeTest(unittest.TestCase):
    RULE = Selection(min_calls=5, min_x2_pct=50)

    def test_verdicts(self):
        good = judge(parse_stats(STATS, "weekly"), self.RULE)
        self.assertTrue(good.good)
        self.assertEqual(good.reason, "x2 on 82% of its 22 calls over 7 days")
        weak = judge(parse_stats({"weekly": {"calloutsWithMultiple": 40, "twoXPercent": 30}}, "weekly"), self.RULE)
        self.assertFalse(weak.good)
        self.assertIn("minimum 50%", weak.reason)
        few = judge(parse_stats({"weekly": {"calloutsWithMultiple": 2, "twoXPercent": 100}}, "weekly"), self.RULE)
        self.assertFalse(few.good)
        self.assertFalse(judge(None, self.RULE).good)

    def test_month_adds_regularity(self):
        week = parse_stats({"weekly": {"calloutsWithMultiple": 22, "twoXPercent": 82}}, "weekly")

        def month(calls, pct):
            return parse_stats({"monthly": {"calloutsWithMultiple": calls, "twoXPercent": pct}}, "monthly")

        rule = Selection(min_calls=5, min_x2_pct=60, month_min_calls=10, month_min_x2_pct=50)
        ok = judge(week, rule, month(100, 78))
        self.assertTrue(ok.good)
        self.assertEqual(ok.reason, "x2 on 82% of its 22 calls over 7 days · 78% over 30 days (100 calls)")
        weak_month = judge(week, rule, month(100, 40))
        self.assertFalse(weak_month.good)
        self.assertIn("40% over 30 days", weak_month.reason)
        self.assertIn("minimum 50%", weak_month.reason)
        young = judge(week, rule, month(8, 100))
        self.assertFalse(young.good)
        self.assertIn("8 calls over 30 days", young.reason)
        # Mois inconnu : on ne retire personne sur un trou de données
        self.assertTrue(judge(week, rule, None).good)
        # Mois désactivé
        self.assertTrue(judge(week, Selection(check_month=False, min_x2_pct=60), month(100, 5)).good)
        # La semaine reste éliminatoire, même avec un bon mois
        self.assertFalse(judge(parse_stats({"weekly": {"calloutsWithMultiple": 22, "twoXPercent": 40}}, "weekly"), rule, month(100, 90)).good)
        # Période jugée = mois : pas de double contrôle
        monthly_rule = Selection(window="monthly", min_x2_pct=60)
        self.assertTrue(judge(month(100, 70), monthly_rule, month(100, 70)).good)

    def test_threshold_is_inclusive(self):
        exact = judge(parse_stats({"weekly": {"calloutsWithMultiple": 5, "twoXPercent": 50}}, "weekly"), self.RULE)
        self.assertTrue(exact.good)


class FormatTest(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(fmt_usd(81195), "$81.2K")
        self.assertEqual(fmt_usd(1_496_374), "$1.50M")
        self.assertEqual(fmt_usd(950), "$950")
        self.assertEqual(fmt_age(14), "14 s")
        self.assertEqual(fmt_age(42 * 60), "42 min")
        self.assertEqual(fmt_age(2 * 3600 + 5 * 60), "2 h 05")
        self.assertEqual(fmt_multiple(2.0), "×2")
        self.assertEqual(fmt_multiple(2.368), "×2.37")
        self.assertEqual([fmt_count(n) for n in (231, 8289, 126966, 2217780, 221_000_000)],
                         ["231", "8.3K", "127K", "2.2M", "221M"])

    def test_mentions_cleaned(self):
        text = "Tailing @[jackduvalcalls](cef4bed6-680b-491c-8089-1f3c6bfe76aa) on this"
        self.assertEqual(clean_thesis(text), "Tailing @jackduvalcalls on this")

    def test_long_thesis_truncated(self):
        self.assertLessEqual(len(clean_thesis("mot " * 2000)), 1201)

    def test_full_call(self):
        callout = parse_feed_item(FEED_ITEM)
        token = TokenInfo(
            name="Justice For The Troy Moose", symbol="Moose", mcap_usd=84006.0, price_usd=0.0000863713,
            liquidity_usd=12731.0, holders=1362, created_ts=NOW - 5000, launchpad="pump.fun", graduated=True,
        )
        text = format_call("cupsey", callout, token, LINKS, NOW, "x2 on 82% of its 22 calls over 7 days")
        self.assertIn(f'New call from <a href="https://pump.fun/profile/{WALLET}">cupsey</a>', text)
        self.assertIn("📈 x2 on 82% of its 22 calls over 7 days", text)
        self.assertIn("<b>$Moose</b> · Justice For The Troy Moose", text)
        self.assertIn(f"<code>{MINT}</code>", text)
        self.assertIn("Mcap at call: <b>$81.2K</b>", text)
        self.assertIn("Current mcap: $84.0K (×1.03)", text)
        self.assertIn("1,362 holders", text)
        self.assertIn("Migrated", text)
        self.assertIn(f'<a href="https://pump.fun/coin/{MINT}">pump.fun</a>', text)
        self.assertIn("Call posted 1 min ago", text)

    def test_x2_time_line(self):
        self.assertEqual(x2_time_text([], []), "")
        self.assertEqual(x2_time_text([60, 90], [60, 90]), "")  # trop peu de recul
        # La médiane, pas la moyenne : un x2 arrivé après 10 heures ne déplace pas le chiffre
        self.assertEqual(x2_time_text([120, 360, 36000], []), "Their x2s usually come within 6 min (across 3 calls that hit x2)")
        # Caller trop récent : le chiffre de tous les callers, et le texte le dit
        self.assertEqual(
            x2_time_text([120], [120, 480, 600, 7200]),
            "x2s usually come within 9 min (all callers, 4 calls that hit x2)",
        )
        text = format_call("cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW, "x2 on 82%", "Their x2s arrive <vite>")
        self.assertIn("📈 x2 on 82%" + chr(10) * 2 + "⏱ Their x2s arrive &lt;vite&gt;" + chr(10), text)
        self.assertNotIn("⏱", format_call("cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW))

    def test_attached_image_link_must_be_https(self):
        callout = parse_feed_item(FEED_ITEM)
        safe = format_call("cupsey", replace(callout, media_url="https://cdn.example/pic.png"), None, LINKS, NOW)
        self.assertIn('<a href="https://cdn.example/pic.png">Attached image</a>', safe)
        for url in ("http://cdn.example/pic.png", "javascript:alert(1)", "tg://resolve?domain=x", "ftp://x/y"):
            self.assertNotIn("Attached image", format_call("cupsey", replace(callout, media_url=url), None, LINKS, NOW), url)

    def test_x2_dip_line(self):
        self.assertEqual(x2_dip_text([], []), "")
        self.assertEqual(x2_dip_text([10, 20], [10, 20]), "")  # trop peu de recul
        # La médiane, pas la moyenne : un call tombé de 80 % avant un x2 tardif ne déplace pas le chiffre
        self.assertEqual(
            x2_dip_text([5, 12, 80], []),
            "Before their x2, their calls usually dip 12% below the call price (across 3 calls that hit x2)",
        )
        # Plus de la moitié jamais sous le prix du call : la ligne le dit, avec leur nombre (la moyenne aurait dit 20 %)
        self.assertEqual(
            x2_dip_text([0, 0, 0.4, 20, 80], []),
            "Before their x2, their calls usually don't drop below the call price (3 of 5 calls that hit x2)",
        )
        # Caller trop récent : le chiffre de tous les callers, et le texte le dit
        self.assertEqual(
            x2_dip_text([40], [40, 10, 6, 30]),
            "Before their x2, the calls usually dip 20% below the call price (all callers, 4 calls that hit x2)",
        )
        self.assertEqual(
            x2_dip_text([40], [40, 0, 0, 0]),
            "Before their x2, the calls usually don't drop below the call price (all callers, 3 of 4 calls that hit x2)",
        )
        text = format_call(
            "cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW, "x2 on 82%", "Their x2s arrive vite", "Avant <leur> x2",
        )
        self.assertIn("⏱ Their x2s arrive vite" + chr(10) * 2 + "📉 Avant &lt;leur&gt; x2" + chr(10), text)
        # Le caller ET tous les callers : deux lignes 📉 collées, sous une seule ligne vide
        both = x2_dip_text([5, 12, 80], [40, 10, 6, 30])
        self.assertEqual(both.split(chr(10))[0], "Before their x2, their calls usually dip 12% below the call price (across 3 calls that hit x2)")
        self.assertEqual(both.split(chr(10))[1], "Before their x2, the calls usually dip 20% below the call price (all callers, 4 calls that hit x2)")
        text = format_call("cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW, "x2 on 82%", "", both)
        self.assertIn(chr(10) * 2 + "📉 Before their x2, their calls" , text)
        self.assertIn("(across 3 calls that hit x2)" + chr(10) + "📉 Before their x2, the calls", text)
        self.assertNotIn("📉", format_call("cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW, "x2 on 82%", "Their x2s"))

    def test_call_without_token_info_uses_feed_names(self):
        text = format_call("cupsey", parse_feed_item(FEED_ITEM), None, LINKS, NOW)
        self.assertIn("<b>$Moose</b> · Justice For The Troy Moose", text)
        self.assertIn("Mcap at call", text)
        self.assertNotIn("Current mcap", text)
        self.assertNotIn("📈", text)

    def test_html_escaped(self):
        callout = Callout("id", WALLET, MINT, NOW - 5, "a <b>bold</b> & risky", None, None, None, symbol="<X>")
        text = format_call("<moi>", callout, None, LINKS, NOW)
        self.assertIn("a &lt;b&gt;bold&lt;/b&gt; &amp; risky", text)
        self.assertIn("$&lt;X&gt;", text)
        self.assertIn("&lt;moi&gt;", text)

    def test_late_call_flagged(self):
        callout = Callout("id", WALLET, MINT, NOW - 20 * 60, "", 1000.0, None, None)
        self.assertIn("⚠️ Call posted 20 min ago", format_call("cupsey", callout, None, LINKS, NOW))

    def test_milestone(self):
        call = TrackedCall("id", "cupsey", MINT, "Moose", NOW - 8040, 321, 81195.0, 0.0000834766, 2.0)
        text = format_milestone(call, 5.0, 5.08, LINKS, NOW)
        self.assertIn("🚀 <b>×5 reached</b> · <b>$Moose</b>", text)
        self.assertIn("Call by cupsey, 2 h 14 ago", text)
        self.assertIn("Mcap at call $81.2K → 📊 $412.5K (×5.08)", text)
        self.assertIn(f"<code>{MINT}</code>", text)

    def test_selection_summary(self):
        rows = [
            CallerRow("u1", WALLET, "cupsey", 1, True, "", 22, 81.8, 4.3),
            CallerRow("u2", "W2", "thedetective", 6, True, "", 73, 82.0, 3.1),
        ]
        text = format_selection(rows, 50, Selection())
        self.assertIn("Good callers: 2 selected out of 50", text)
        self.assertIn("x2 on at least 60% of calls, minimum 5 calls over 7 days", text)
        self.assertIn("and at least 50% over 30 days (minimum 10 calls)", text)
        no_month = format_selection(rows, 50, Selection(check_month=False))
        self.assertNotIn("30 days", no_month)
        self.assertIn("1. <b>cupsey</b> · 82% x2 · 22 calls", text)
        self.assertIn("6. <b>thedetective</b>", text)
        self.assertIn("No caller", format_selection([], 50, Selection()))

    def test_long_selection_summary_fits_in_one_message(self):
        rows = [CallerRow(f"u{i}", "W", f"caller_avec_un_nom_long_{i}", i, True, "", 20, 60.0, 2.0) for i in range(200)]
        text = format_selection(rows, 200, Selection())
        self.assertLess(len(text), 4096)
        self.assertIn("… and 160 more", text)

    def test_change_announcements(self):
        added = format_change("cupsey", WALLET, ADDED, "x2 on 82% of its 22 calls over 7 days")
        self.assertIn("➕", added)
        self.assertIn("added to the good callers", added)
        removed = format_change("cupsey", WALLET, REMOVED, "x2 on 30% de ses 22 calls sur 7 jours (minimum 50%)")
        self.assertIn("➖", removed)
        self.assertIn("minimum 50%", removed)


if __name__ == "__main__":
    unittest.main()
