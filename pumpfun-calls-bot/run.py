"""
Sélectionne les bons callers de pump.fun, relaie leurs calls vers un channel Telegram et
prévient quand un call atteint x2, x5, x10, x20.

Usage :
    python run.py              lance le bot (Ctrl+C pour l'arrêter)
    python run.py --test       envoie le call le plus récent du site, pour vérifier le réglage
    python run.py --callers    affiche la liste actuelle des bons callers
    python run.py --channels   liste les channels où le bot Telegram a vu passer un message
    python run.py --card       fabrique un aperçu de l'image envoyée aux gros paliers, sans l'envoyer
    python run.py --video      fabrique un aperçu de la vidéo envoyée aux gros paliers, sans l'envoyer
    python run.py --console    affiche les messages dans la console au lieu de les envoyer
    python run.py --live       écoute le canal direct de pump.fun 2 minutes et dit s'il est rapide, sans rien envoyer
"""

import argparse
import asyncio
import logging
import os
import sys
import time

import aiohttp

from callsbot.agent import AgentDesk
from callsbot.bot import SCAN_REQUEST, Bot
from callsbot.config import Config, ConfigError, load_config
from callsbot.discord import Discord, Mirror
from callsbot.holders import Holders, HoldersError
from callsbot.inbox import Inbox, start_inbox
from callsbot.live import LiveError, LiveFeed
from callsbot.log import setup_logging
from callsbot.message import format_call, format_milestone, rule_text
from callsbot.prices import Prices
from callsbot.pumpfun import ApiError, PumpFun
from callsbot.store import Store, TrackedCall
from callsbot.market import MarketData
from callsbot.telegram import Console, SendError, Telegram, save_card
from callsbot.tokens import TokenLookup

log = logging.getLogger("run")


def acquire_lock(path):
    """Empêche deux bots de tourner en même temps : ils enverraient chaque call en double."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


INSTALL = "venv\\Scripts\\python.exe -m pip install -r requirements.txt"


def card_maker(session, video: bool = False):
    """
    La fabrique d'images de calls, ou None si Pillow manque : les alertes partent alors en texte.
    video : elle fabrique aussi les vidéos, si ffmpeg est là ; sinon les alertes gardent l'image.
    """
    try:
        from callsbot.card import CardMaker
        from callsbot.video import Film, find_ffmpeg
    except ImportError:
        log.warning("Pillow is not installed: alerts without an image. To install it: %s", INSTALL)
        return None
    film = None
    if video:
        ffmpeg = find_ffmpeg()
        if ffmpeg:
            film = Film(ffmpeg)
            log.info("Big-milestone alerts as video (%.1f s, ffmpeg found)", film.duration_s)
        else:
            log.warning("ffmpeg is not installed: alerts with the image, no video. To install it: %s", INSTALL)
    return CardMaker(MarketData(session), film=film)


def discord_mirror(cfg: Config, session, store, dry: bool):
    """
    La copie d'une partie des calls vers Discord, ou None si elle n'est pas réglée.
    Rien ne part sur Discord en mode console ou sans Telegram : la copie suit les calls vraiment relayés.
    """
    if not cfg.discord.enabled:
        return None
    if not cfg.discord_webhook_url:
        log.warning("[discord] is enabled but DISCORD_WEBHOOK_URL is empty in .env: nothing is sent to Discord")
        return None
    if dry:
        log.info("Discord: nothing is sent while calls are not going out on Telegram")
        return None
    rule = cfg.discord
    log.info(
        "Discord: 1 call in %d from %s copied under the name \"%s\"", rule.every, ", ".join(rule.callers), rule.username
    )
    return Mirror(rule, Discord(session, cfg.discord_webhook_url, rule.username, rule.avatar_url), store, cfg.links)


async def preview_card(cfg: Config, video: bool = False) -> int:
    """
    Fabrique l'image du call relayé qui est monté le plus haut, telle qu'elle serait partie
    à son sommet, et l'ouvre. Rien n'est envoyé ni noté dans la mémoire du bot.
    video : fabrique et ouvre la vidéo du même call à la place.
    """
    try:
        from callsbot.card import MASCOT, Scene, card_data
        from callsbot.video import Film, VideoError, find_ffmpeg
    except ImportError:
        print(f"Pillow is not installed: {INSTALL}")
        return 1
    film = None
    if video:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            print(f"ffmpeg is not installed: {INSTALL}")
            return 1
        film = Film(ffmpeg)
    if not cfg.db_path.exists():
        print("The bot has not run yet: no call to draw.")
        return 1
    store = Store(cfg.db_path)
    try:
        best = store.best_call()
        # L'heure de pump.fun, comme le bot : celle de ce PC peut être décalée
        now = time.time() + float(store.get("clock_offset") or 0)
    finally:
        store.close()
    if best is None:
        print("No relayed call has a recorded price yet: run this command again later.")
        return 1
    call, multiple = best
    async with aiohttp.ClientSession() as session:
        source = MarketData(session)
        # Deux lectures : la première situe le sommet, la seconde cadre le graphique dessus
        for _ in range(2):
            market = await source.fetch(call.mint, call.created_ts, now)
            after = [k for k in market.candles if k.ts + market.candle_s > call.created_ts]
            if not after:
                break
            top = max(after, key=lambda k: k.high)
            market.candles = [k for k in market.candles if k.ts <= top.ts]
            multiple, now = top.high / call.price_usd, min(top.ts + market.candle_s, now)
    reached = max((m for m in cfg.alerts.multiples if m <= multiple), default=cfg.alerts.multiples[0])
    data = card_data(call, reached, multiple, now, market)
    started = time.perf_counter()
    if film is None:
        path = save_card(await asyncio.to_thread(lambda: Scene(data, MASCOT).png()), "apercu")
    else:
        try:
            clip = await asyncio.to_thread(lambda: film.shoot(Scene(data, MASCOT, film.moments)))
        except VideoError as e:
            print(f"Video failed: {e}")
            return 1
        path = save_card(clip, "apercu", ".mp4")
        print(f"Video of {film.duration_s:.1f} s, {len(clip) / 1024:.0f} KB, made in {time.perf_counter() - started:.1f} s")
    print(f"Preview: call by {call.caller} on ${call.symbol} (×{multiple:.2f}), {len(market.candles)} candles\n{path}")
    if sys.platform == "win32":
        os.startfile(path)
    return 0


async def run_bot(cfg: Config, console: bool) -> int:
    async with aiohttp.ClientSession() as session:
        dry = console or not cfg.telegram_ready
        if dry:
            sender = Console()
            if not console:
                log.warning(
                    "Telegram is not configured (.env): messages are shown here and not sent"
                )
        else:
            sender = Telegram(session, cfg.telegram_token, cfg.telegram_chat_id, cfg.link_preview)
            try:
                log.info("Telegram bot @%s, sending to %s", await sender.me(), cfg.telegram_chat_id)
            except SendError as e:
                if e.permanent:
                    log.error("Telegram: %s", e)
                    return 2
                log.warning("Telegram: %s (the bot will retry)", e)
        store = Store(cfg.db_path)
        tokens = TokenLookup(session)
        inbox = None
        # Agent IA sur WhatsApp ([agent]) : ses questions passent par la boîte de réception, qui doit donc être ouverte
        agent = None
        if cfg.agent.enabled:
            if cfg.extension.enabled:
                agent = AgentDesk(cfg.agent, sender, dry=dry)
            else:
                log.warning("[agent] is enabled but [extension] is disabled: the AI agent needs it, no call is asked")
        try:
            if cfg.extension.enabled:
                inbox = await start_inbox(Inbox(cfg, tokens, sender, store, dry=dry, agent=agent))
                if inbox is None:
                    agent = None  # port pris : l'extension WhatsApp ne pourra pas venir chercher les questions
            if agent is not None:
                log.info(
                    "AI agent: each relayed call is asked on WhatsApp (whatsapp-agent extension), at most %d per hour",
                    cfg.agent.max_per_hour,
                )
            cards = card_maker(session, cfg.alerts.video) if cfg.alerts.image_from else None
            mirror = discord_mirror(cfg, session, store, dry)
            pump = PumpFun(session, cfg.interval_s)
            bot = Bot(
                cfg, pump, tokens, Prices(session), sender, store, dry=dry, cards=cards, mirror=mirror,
                holders=Holders(session, cfg.live.rpc_url) if cfg.live.enabled else None, agent=agent,
            )
            # Scan manuel : la commande /scan d'abo-bot pose ce fichier à côté de la base, le bot le prend au tour suivant
            bot.scan_request = cfg.db_path.parent / SCAN_REQUEST
            if cfg.live.enabled:
                # Le canal direct remet ce qu'il reçoit au bot ; le sujet à écouter est celui que donne le flux
                bot.live = LiveFeed(session, bot.on_head, lambda: pump.live_subject)
            await bot.run()
        finally:
            if inbox is not None:
                await inbox.cleanup()
            store.close()
    return 0


async def send_test(cfg: Config) -> int:
    """
    Envoie le call le plus récent du site, quel qu'en soit l'auteur, suivi d'un exemple
    d'alerte de palier en réponse, sans rien noter dans la mémoire du bot. Sans Telegram
    configuré, les messages sont seulement affichés.
    """
    async with aiohttp.ClientSession() as session:
        try:
            if cfg.telegram_ready:
                sender = Telegram(session, cfg.telegram_token, cfg.telegram_chat_id, cfg.link_preview)
                print(f"Telegram bot: @{await sender.me()}")
            else:
                sender = Console()
            callouts, _ = await PumpFun(session, cfg.interval_s).feed_new()
            if not callouts:
                print("The pump.fun call feed is empty for now.")
                return 1
            callout = callouts[0]
            token = await TokenLookup(session).lookup(callout.mint)
            text = "🧪 <b>Test message</b> (a random call, not a selection)\n\n" + format_call(
                callout.user_name or "unknown", callout, token, cfg.links, time.time()
            )
            message_id = await sender.send(text)
            if callout.price_usd:
                example = TrackedCall(
                    callout.id, callout.user_name or "unknown", callout.mint, callout.symbol, callout.created_ts,
                    message_id, callout.mcap_usd, callout.price_usd, 0.0,
                )
                alert = "🧪 <b>Example alert</b> (fictional: this call did not hit x2)\n\n" + format_milestone(
                    example, cfg.alerts.multiples[0], cfg.alerts.multiples[0], cfg.links, time.time()
                )
                await sender.send(alert, reply_to=message_id)
        except (SendError, ApiError) as e:
            print(f"Failed: {e}")
            return 1
    if cfg.telegram_ready:
        print(f"Sent: a test call and an example alert are in channel {cfg.telegram_chat_id}.")
    else:
        print("Preview only: fill in TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env to send it.")
    return 0


async def watch_live(cfg: Config, seconds: float = 120.0) -> int:
    """
    Écoute le canal direct de pump.fun et dit ce qu'il vaut en ce moment : son rythme, le retard des calls
    qu'il annonce, et combien auraient fait relever le flux (token détenu par un caller suivi). Rien n'est
    envoyé, rien n'est demandé au flux de pump.fun, rien n'est écrit : peut tourner pendant que le bot tourne.
    """
    wallets: list[str] = [account.wallet for account in cfg.accounts]
    called: set[tuple[str, str]] = set()  # (wallet, token) des calls déjà notés : un nouveau call dessus vient d'un autre
    if cfg.db_path.exists():
        store = Store(cfg.db_path)
        try:
            wallets += [row.wallet for row in store.good_callers() if row.wallet not in wallets]
            called = set(store.db.execute("SELECT wallet, mint FROM calls"))
        finally:
            store.close()
    print(f"Listening to the pump.fun live channel for {seconds:.0f} s ({len(wallets)} followed wallets)...")
    seen: set[str] = set()
    delays: list[float] = []
    gaps: list[float] = []
    state = {"last": None, "alarms": 0, "rpc_errors": 0, "fast_checks": 0, "checks": 0}

    async with aiohttp.ClientSession() as session:
        holders = Holders(session, cfg.live.rpc_url)

        async def on_head(as_of, rows):
            now = time.monotonic()
            if state["last"] is not None:
                gaps.append(now - state["last"])
            state["last"] = now
            new = [row for row in rows if row.id not in seen]
            first = not seen
            seen.update(row.id for row in new)
            if first or not new:
                return
            delays.extend(as_of - row.created_ts for row in new)
            if not wallets:
                return
            try:
                held = await holders.held(wallets, sorted({row.mint for row in new}))
            except HoldersError as e:
                state["rpc_errors"] += 1
                print(f"  Solana RPC: {e}")
                return
            for row in new:
                owners = [w for w in wallets if (w, row.mint) in held and (w, row.mint) not in called]
                if owners:
                    state["alarms"] += 1
                    print(f"  {as_of - row.created_ts:4.1f} s after it was published: call on {row.mint}, a token held by {len(owners)} followed wallet(s)")

        feed = LiveFeed(session, on_head)
        try:
            await feed.access()
        except LiveError as e:
            print(f"Live channel unusable: {e}")
            return 1
        task = asyncio.create_task(feed.run())
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            await asyncio.sleep(1)
            state["checks"] += 1
            state["fast_checks"] += feed.fast()
        task.cancel()
        messages = feed.messages

    if not messages:
        print("No message received: the live channel is silent right now. The bot polls at its regular pace meanwhile.")
        return 1
    print(f"{messages} messages, {len(delays)} new calls announced.")
    if gaps:
        print(f"Time between two messages: median {sorted(gaps)[len(gaps) // 2]:.1f} s, longest {max(gaps):.1f} s.")
    if delays:
        delays.sort()
        print(
            f"Delay between a call and its announcement: median {delays[len(delays) // 2]:.1f} s,"
            f" 90 % under {delays[int(len(delays) * 0.9)]:.1f} s, longest {delays[-1]:.1f} s."
        )
    share = 100 * state["fast_checks"] / max(1, state["checks"])
    print(f"Fast (usable by the bot) {share:.0f} % of the time. Calls that would have made the bot poll at once: {state['alarms']}.")
    if share < 50:
        print("Right now the channel is slower than regular polling: the bot would not rely on it.")
    return 0


def show_callers(cfg: Config) -> int:
    if not cfg.db_path.exists():
        print("The bot has not run yet: the list will be built on its first launch.")
        return 1
    store = Store(cfg.db_path)
    try:
        good = store.good_callers()
        last = float(store.get("selection_ts") or 0)
    finally:
        store.close()
    print(f"{len(good)} good callers. {rule_text(cfg.selection)}")
    if last:
        print(f"Last selection finished on {time.strftime('%Y-%m-%d at %H:%M', time.localtime(last))}.")
    else:
        print("First selection in progress: the list fills in over the next minutes.")
    for row in good:
        print(f"  {row.rank:>3}. {row.name:<24} {row.reason}")
    return 0


async def list_channels(cfg: Config) -> int:
    if not cfg.telegram_token:
        print("Fill in TELEGRAM_BOT_TOKEN in .env first")
        return 2
    async with aiohttp.ClientSession() as session:
        try:
            chats = await Telegram(session, cfg.telegram_token, "").seen_chats()
        except SendError as e:
            print(f"Failed: {e}")
            return 1
    if not chats:
        print(
            "No channel seen. Add the bot as a channel administrator, post a message\n"
            "in the channel, then run this command again."
        )
        return 1
    print("Channels and groups seen by the bot (value to put in TELEGRAM_CHAT_ID):")
    for chat in chats:
        print(f"  {chat['id']}   {chat.get('title') or ''}   ({chat.get('type')})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Calls from good pump.fun callers, relayed to Telegram")
    parser.add_argument("--config", default=None, help="path to the configuration file (default: config.toml)")
    parser.add_argument("--test", action="store_true", help="send a test call to check the setup")
    parser.add_argument("--callers", action="store_true", help="show the current list of good callers")
    parser.add_argument("--channels", action="store_true", help="list the channels seen by the Telegram bot")
    parser.add_argument("--card", action="store_true", help="build a preview of a call image, without sending it")
    parser.add_argument("--video", action="store_true", help="build a preview of a call video, without sending it")
    parser.add_argument("--console", action="store_true", help="print messages instead of sending them")
    parser.add_argument("--live", action="store_true", help="listen to the pump.fun live channel and report how fast it is")
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Configuration error: {e}")
        return 2

    try:
        if args.test:
            return asyncio.run(send_test(cfg))
        if args.callers:
            return show_callers(cfg)
        if args.channels:
            return asyncio.run(list_channels(cfg))
        if args.card or args.video:
            return asyncio.run(preview_card(cfg, video=args.video))
        if args.live:
            return asyncio.run(watch_live(cfg))

        lock = acquire_lock(cfg.db_path.with_name("bot.lock"))
        if lock is None:
            print("The bot is already running (another window is open): this one does nothing.")
            return 1
        setup_logging(cfg.log_path)
        try:
            return asyncio.run(run_bot(cfg, args.console))
        except Exception:
            log.exception("Stopped on an unexpected error")
            return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
