"""Mise en forme des messages Telegram (HTML) : calls, paliers atteints, liste des bons callers."""

from __future__ import annotations

import html
import re
import statistics

from .config import Link, Selection
from .pumpfun import Callout
from .store import ADDED, CallerRow, TrackedCall
from .tokens import TokenInfo

# Mention d'un autre compte dans une thèse : @[pseudo](identifiant)
MENTION_RE = re.compile(r"@\[([^\]]+)\]\([0-9a-fA-F-]{36}\)")
THESIS_MAX_CHARS = 1200
# Au-delà, le prix a eu le temps de bouger : le message le dit
LATE_AFTER_S = 300
LIST_MAX_LINES = 40
SIGNAL_CONTEXT_MAX_CHARS = 600
TWEET_MAX_CHARS = 900
# Nature d'un message d'un compte suivi -> ce qu'on en dit
KIND_LABELS = {"post": "posted", "quote": "quoted a post", "reply": "replied", "retweet": "reposted"}
# Sites lus par l'extension Chrome -> nom affiché dans les messages
SOURCES = {"j7tracker.io": "J7Tracker", "j7tracker.co": "J7Tracker"}


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def fmt_usd(value: float) -> str:
    for threshold, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= threshold:
            scaled = value / threshold
            return f"${scaled:.2f}{suffix}" if scaled < 10 else f"${scaled:.1f}{suffix}"
    return f"${value:.0f}"


def fmt_int(value: int) -> str:
    return f"{value:,}"


def fmt_multiple(value: float) -> str:
    """×2 pour un palier, ×2.37 pour une mesure."""
    return f"×{value:g}" if float(value).is_integer() else f"×{value:.2f}"


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes:02d}"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


# En dessous de ce nombre de calls montés à x2, le temps affiché (et la baisse avant le x2) ne voudrait rien dire
X2_TIME_MIN_CALLS = 3


def x2_time_text(own: list[float], everyone: list[float]) -> str:
    """
    La ligne « temps pour faire x2 » d'un call. own : temps mis par les calls de ce caller montés à x2,
    everyone : par ceux de tous les callers (utilisé tant que ce caller en a trop peu). "" si trop peu de recul.

    C'est la médiane (la moitié des x2 arrivent plus vite, l'autre moitié plus tard), pas la moyenne :
    mesuré le 4 octobre 2026 sur 49 calls, la moyenne était de 98 min pour une médiane de 8 min, tirée
    vers le haut par quelques x2 arrivés après des heures. Seuls les calls montés à x2 comptent :
    ce n'est pas une promesse que le call fera x2.
    """
    if len(own) >= X2_TIME_MIN_CALLS:
        return f"Their x2s usually come within {fmt_age(statistics.median(own))} (across {len(own)} calls that hit x2)"
    if len(everyone) >= X2_TIME_MIN_CALLS:
        return f"x2s usually come within {fmt_age(statistics.median(everyone))} (all callers, {len(everyone)} calls that hit x2)"
    return ""


# Baisse avant le x2 : en dessous de ce pourcentage, le prix n'est pas considéré comme repassé sous celui du
# call (le prix du call vient de pump.fun, les relevés de DexScreener : ils ne tombent pas juste à 1 % près)
X2_DIP_NOISE_PCT = 1.0


def _dip_line(dips: list[float], whose: str, scope: str) -> str:
    """Une ligne « baisse avant le x2 » pour un groupe de calls (ceux d'un caller, ou ceux de tous les callers)."""
    median = statistics.median(dips)
    if median >= X2_DIP_NOISE_PCT:
        return (
            f"Before their x2, {whose} calls usually dip {median:.0f}% below the call price"
            f" ({scope or 'across '}{len(dips)} calls that hit x2)"
        )
    held = sum(dip < X2_DIP_NOISE_PCT for dip in dips)
    return (
        f"Before their x2, {whose} calls usually don't drop below the call price"
        f" ({scope}{held} of {len(dips)} calls that hit x2)"
    )


def x2_dip_text(own: list[float], everyone: list[float]) -> str:
    """
    Les lignes « baisse avant le x2 » d'un call, séparées par un retour à la ligne : d'abord celle de ce caller,
    puis celle de tous les callers (médiane de l'ensemble). own : baisse subie avant leur x2 par les calls de ce
    caller, en % sous le prix du call (Store.x2_dips) ; everyone : par ceux de tous les callers.
    Une ligne n'apparaît que s'il y a assez de recul pour elle (X2_TIME_MIN_CALLS calls montés à x2) ;
    "" si aucune des deux n'en a.

    C'est la médiane (la moitié des calls baissent moins, l'autre moitié plus), pas la moyenne que zig avait
    demandée. Mesuré le 5 octobre 2026 sur 73 de ses calls montés à x2 (bougies d'une minute de GeckoTerminal) :
    44 ne repassent pas sous le prix du call, et 7 chutent de 65 à 82 % puis font x2, le plus souvent des
    heures plus tard. La moyenne (13 %) mélange les deux et donne une baisse qu'aucun call ne fait vraiment. Quand
    plus de la moitié ne sont pas repassés sous le prix du call, la ligne le dit et donne leur nombre.

    Seuls les calls montés à x2 comptent : ce n'est ni une promesse de x2, ni la preuve qu'un call qui baisse
    autant remontera (ceux qui n'ont jamais fait x2, souvent tombés bien plus bas, ne sont pas dans ce chiffre).
    """
    lines = []
    if len(own) >= X2_TIME_MIN_CALLS:
        lines.append(_dip_line(own, "their", ""))
    if len(everyone) >= X2_TIME_MIN_CALLS:
        lines.append(_dip_line(everyone, "the", "all callers, "))
    return "\n".join(lines)


def clean_thesis(text: str) -> str:
    text = MENTION_RE.sub(r"@\1", text or "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > THESIS_MAX_CHARS:
        text = text[:THESIS_MAX_CHARS].rstrip() + "…"
    return text


def multiple_since_call(callout: Callout, token: TokenInfo | None) -> float | None:
    """Prix actuel rapporté au prix du call (×2 = le prix a doublé depuis)."""
    if token is None:
        return None
    if token.price_usd and callout.price_usd:
        return token.price_usd / callout.price_usd
    if token.mcap_usd and callout.mcap_usd:
        return token.mcap_usd / callout.mcap_usd
    return None


def link_row(links: list[Link], mint: str) -> str:
    return " · ".join(f'<a href="{esc(link.url.replace("{mint}", mint))}">{esc(link.label)}</a>' for link in links)


def token_title(symbol: str, name: str) -> str:
    if symbol:
        title = f"<b>${esc(symbol)}</b>"
        if name and name.lower() != symbol.lower():
            title += f" · {esc(name)}"
        return title
    return f"<b>{esc(name)}</b>" if name else ""


def token_details(token: TokenInfo | None, now: float) -> str:
    """Liquidité, détenteurs, âge et statut du token, sur une ligne. Vide si rien n'est connu."""
    details = []
    if token:
        if token.liquidity_usd:
            details.append(f"Liquidity {fmt_usd(token.liquidity_usd)}")
        if token.holders:
            details.append(f"{fmt_int(token.holders)} holders")
        if token.created_ts and now > token.created_ts:
            details.append(f"Age {fmt_age(now - token.created_ts)}")
        if token.graduated is not None:
            details.append("Migrated" if token.graduated else "Bonding curve")
    return " · ".join(details)


def source_label(host: str) -> str:
    """Nom lisible du site où l'extension a repéré un token."""
    host = (host or "").lower().removeprefix("www.")
    for domain, label in SOURCES.items():
        if host == domain or host.endswith("." + domain):
            return label
    return host or "the extension"


def fmt_count(value: int) -> str:
    """Un nombre d'abonnés : 126 966 -> 127K, 8 289 -> 8.3K, 221 000 000 -> 221M."""
    for threshold, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= threshold:
            scaled = value / threshold
            text = f"{scaled:.0f}" if scaled >= 100 else f"{scaled:.1f}".removesuffix(".0")
            return text + suffix
    return str(int(value))


def format_signal(
    host: str, mint: str, token: TokenInfo, context: str, tweet: str, links: list[Link], now: float,
    author: str = "", followers: int | None = None,
) -> str:
    """Le message d'un token repéré par l'extension Chrome sur une page que l'utilisateur a ouverte."""
    lines = [f"📡 <b>Spotted on {esc(source_label(host))}</b>"]
    if author:
        handle = author if author.startswith("@") else "@" + author
        line = f'👤 <a href="https://x.com/{esc(handle[1:])}">{esc(handle)}</a>'
        if followers is not None:
            line += f" · {fmt_count(followers)} followers"
        lines.append(line)
    lines.append("")
    title = token_title(token.symbol, token.name)
    if title:
        lines.append(title)
    lines.append(f"<code>{esc(mint)}</code>")

    # Le texte qui entourait l'adresse sur la page ; rien à citer s'il ne contient que l'adresse
    text = clean_thesis(context)
    if len(text) > SIGNAL_CONTEXT_MAX_CHARS:
        text = text[:SIGNAL_CONTEXT_MAX_CHARS].rstrip() + "…"
    if text.replace(mint, "").strip():
        lines += ["", f"💬 <i>{esc(text)}</i>"]
    if tweet.startswith(("https://x.com/", "https://twitter.com/")):
        lines.append(f'🔗 <a href="{esc(tweet)}">View tweet</a>')

    lines.append("")
    if token.mcap_usd:
        lines.append(f"📊 Mcap: <b>{fmt_usd(token.mcap_usd)}</b>")
    details = token_details(token, now)
    if details:
        lines.append("💧 " + details)
    if links:
        lines += ["", link_row(links, mint)]
    return "\n".join(lines)


def format_tweet(
    author: str, name: str, followers: int | None, kind: str, text: str, url: str,
    mint: str, token: TokenInfo | None, links: list[Link], now: float,
) -> str:
    """Le message d'un compte suivi (grande personnalité) lu par l'extension Chrome sur J7Tracker."""
    handle = author.lstrip("@")
    on_truth = "truthsocial.com" in url
    profile = f"https://truthsocial.com/@{handle}" if on_truth else f"https://x.com/{handle}"
    who = f'<a href="{esc(profile)}">@{esc(handle)}</a>'
    if name and name.lower() != handle.lower():
        who = f"<b>{esc(name)}</b> ({who})"
    line = f"🗣 {who} {KIND_LABELS.get(kind, KIND_LABELS['post'])}"
    if on_truth:
        line += " on Truth Social"
    lines = [line]
    if followers is not None:
        lines.append(f"👥 {fmt_count(followers)} followers")

    body = clean_thesis(text)
    if len(body) > TWEET_MAX_CHARS:
        body = body[:TWEET_MAX_CHARS].rstrip() + "…"
    if body:
        lines += ["", f"💬 <i>{esc(body)}</i>"]
    if url:
        lines += ["", f'🔗 <a href="{esc(url)}">View post</a>']

    if token is not None and mint:
        lines.append("")
        title = token_title(token.symbol, token.name)
        if title:
            lines.append(title)
        lines.append(f"<code>{esc(mint)}</code>")
        if token.mcap_usd:
            lines.append(f"📊 Mcap: <b>{fmt_usd(token.mcap_usd)}</b>")
        details = token_details(token, now)
        if details:
            lines.append("💧 " + details)
        if links:
            lines += ["", link_row(links, mint)]
    return "\n".join(lines)


def format_call(
    caller: str, callout: Callout, token: TokenInfo | None, links: list[Link], now: float, record: str = "",
    x2_time: str = "", x2_dip: str = "", odds: str = "",
) -> str:
    """
    Le message d'un nouveau call. record : la réussite du caller, affichée sous son nom.
    x2_time : le temps que mettent d'habitude ses calls à faire x2 (x2_time_text), affiché dessous.
    x2_dip : de combien ils baissent en moyenne avant ce x2 (x2_dip_text), affiché dessous.
    odds : les chances de x5 / x10 / x20 de CE call (odds_text), affichées encore dessous.
    """
    profile = f"https://pump.fun/profile/{callout.wallet}"
    lines = [f'🔔 <b>New call from <a href="{esc(profile)}">{esc(caller)}</a></b>']
    # Une ligne vide entre chaque section du haut (réussite, temps pour x2, baisse avant x2) : plus lisible
    if record:
        lines += ["", f"📈 {esc(record)}"]
    if x2_time:
        lines += ["", f"⏱ {esc(x2_time)}"]
    if x2_dip:
        # Une ligne 📉 par groupe (le caller, puis tous les callers), collées entre elles
        lines += [""] + [f"📉 {esc(line)}" for line in x2_dip.split("\n")]
    if odds:
        lines += ["", f"🎲 {esc(odds)}"]
    lines.append("")

    title = token_title(
        (token.symbol if token else "") or callout.symbol, (token.name if token else "") or callout.coin_name
    )
    if title:
        lines.append(title)
    lines.append(f"<code>{esc(callout.mint)}</code>")

    thesis = clean_thesis(callout.thesis)
    if thesis:
        lines += ["", f"💬 <i>{esc(thesis)}</i>"]
    if callout.media_url and callout.media_url.startswith("https://"):
        lines.append(f'📎 <a href="{esc(callout.media_url)}">Attached image</a>')

    lines.append("")
    if callout.mcap_usd:
        lines.append(f"🎯 Mcap at call: <b>{fmt_usd(callout.mcap_usd)}</b>")
    if token and token.mcap_usd:
        line = f"📊 Current mcap: {fmt_usd(token.mcap_usd)}"
        multiple = multiple_since_call(callout, token)
        if multiple:
            line += f" (×{multiple:.2f})"
        lines.append(line)

    details = token_details(token, now)
    if details:
        lines.append("💧 " + details)

    age = now - callout.created_ts
    if age > LATE_AFTER_S:
        lines.append(f"⚠️ Call posted {fmt_age(age)} ago: the price may have moved")
    else:
        lines.append(f"🕒 Call posted {fmt_age(age)} ago")

    if links:
        lines += ["", link_row(links, callout.mint)]
    return "\n".join(lines)


def format_milestone(call: TrackedCall, milestone: float, multiple: float, links: list[Link], now: float) -> str:
    """L'alerte envoyée quand un call relayé atteint un palier (x2, x5, x10, x20)."""
    title = token_title(call.symbol, "") or f"<code>{esc(call.mint[:6])}…</code>"
    lines = [
        f"🚀 <b>{fmt_multiple(milestone)} reached</b> · {title}",
        f"Call by {esc(call.caller)}, {fmt_age(now - call.created_ts)} ago",
    ]
    if call.mcap_usd:
        lines.append(
            f"🎯 Mcap at call {fmt_usd(call.mcap_usd)} → 📊 {fmt_usd(call.mcap_usd * multiple)} ({fmt_multiple(multiple)})"
        )
    else:
        lines.append(f"📊 Current price: {fmt_multiple(multiple)} the call price")
    lines.append(f"<code>{esc(call.mint)}</code>")
    if links:
        lines += ["", link_row(links, call.mint)]
    return "\n".join(lines)


def rule_text(rule: Selection) -> str:
    text = (
        f"Selected: x2 on at least {rule.min_x2_pct:.0f}% of calls, "
        f"minimum {rule.min_calls} calls over {rule.window_label}"
    )
    if rule.check_month and rule.window != "monthly":
        # Régularité : le critère doit aussi tenir sur 30 jours
        text += f", and at least {rule.month_min_x2_pct:.0f}% over 30 days (minimum {rule.month_min_calls} calls)"
    return text + "."


def format_selection(good: list[CallerRow], examined: int, rule: Selection) -> str:
    """Le bilan envoyé quand la liste des bons callers est établie pour la première fois."""
    lines = [
        f"📋 <b>Good callers: {len(good)} selected out of {examined}</b>",
        f"pump.fun ranking of the best-rewarded callers over 7 days. {rule_text(rule)}",
        "",
    ]
    for row in good[:LIST_MAX_LINES]:
        lines.append(f"{row.rank}. <b>{esc(row.name)}</b> · {row.x2_pct or 0:.0f}% x2 · {row.calls or 0} calls")
    if len(good) > LIST_MAX_LINES:
        lines.append(f"… and {len(good) - LIST_MAX_LINES} more")
    if not good:
        lines.append("No caller in the ranking meets the criteria right now.")
    return "\n".join(lines)


def format_change(name: str, wallet: str, change: str, reason: str) -> str:
    """Un caller entre dans la liste des bons callers, ou en sort."""
    profile = f'<a href="https://pump.fun/profile/{esc(wallet)}">{esc(name)}</a>'
    if change == ADDED:
        return f"➕ <b>{profile} added to the good callers</b>\n{esc(reason)}"
    return f"➖ <b>{profile} removed from the good callers</b>\n{esc(reason)}"
