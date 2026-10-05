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
"""

import argparse
import asyncio
import logging
import os
import sys
import time

import aiohttp

from callsbot.bot import Bot
from callsbot.config import Config, ConfigError, load_config
from callsbot.discord import Discord, Mirror
from callsbot.inbox import Inbox, start_inbox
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
        log.warning("Pillow n'est pas installé : alertes sans image. Pour l'installer : %s", INSTALL)
        return None
    film = None
    if video:
        ffmpeg = find_ffmpeg()
        if ffmpeg:
            film = Film(ffmpeg)
            log.info("Alertes des gros paliers en vidéo (%.1f s, ffmpeg trouvé)", film.duration_s)
        else:
            log.warning("ffmpeg n'est pas installé : alertes avec l'image, sans vidéo. Pour l'installer : %s", INSTALL)
    return CardMaker(MarketData(session), film=film)


def discord_mirror(cfg: Config, session, store, dry: bool):
    """
    La copie d'une partie des calls vers Discord, ou None si elle n'est pas réglée.
    Rien ne part sur Discord en mode console ou sans Telegram : la copie suit les calls vraiment relayés.
    """
    if not cfg.discord.enabled:
        return None
    if not cfg.discord_webhook_url:
        log.warning("[discord] est activé mais DISCORD_WEBHOOK_URL est vide dans .env : rien ne part sur Discord")
        return None
    if dry:
        log.info("Discord : rien n'est envoyé tant que les calls ne partent pas sur Telegram")
        return None
    rule = cfg.discord
    log.info(
        "Discord : 1 call sur %d de %s recopié sous le nom « %s »", rule.every, ", ".join(rule.callers), rule.username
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
        print(f"Pillow n'est pas installé : {INSTALL}")
        return 1
    film = None
    if video:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            print(f"ffmpeg n'est pas installé : {INSTALL}")
            return 1
        film = Film(ffmpeg)
    if not cfg.db_path.exists():
        print("Le bot n'a pas encore tourné : aucun call à dessiner.")
        return 1
    store = Store(cfg.db_path)
    try:
        best = store.best_call()
        # L'heure de pump.fun, comme le bot : celle de ce PC peut être décalée
        now = time.time() + float(store.get("clock_offset") or 0)
    finally:
        store.close()
    if best is None:
        print("Aucun call relayé n'a encore de prix relevé : relance cette commande plus tard.")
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
            print(f"Vidéo impossible : {e}")
            return 1
        path = save_card(clip, "apercu", ".mp4")
        print(f"Vidéo de {film.duration_s:.1f} s, {len(clip) / 1024:.0f} Ko, fabriquée en {time.perf_counter() - started:.1f} s")
    print(f"Aperçu : call de {call.caller} sur ${call.symbol} (×{multiple:.2f}), {len(market.candles)} bougies\n{path}")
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
                    "Telegram n'est pas configuré (.env) : les messages s'affichent ici et ne sont pas envoyés"
                )
        else:
            sender = Telegram(session, cfg.telegram_token, cfg.telegram_chat_id, cfg.link_preview)
            try:
                log.info("Bot Telegram @%s, envoi vers %s", await sender.me(), cfg.telegram_chat_id)
            except SendError as e:
                if e.permanent:
                    log.error("Telegram : %s", e)
                    return 2
                log.warning("Telegram : %s (le bot réessaiera)", e)
        store = Store(cfg.db_path)
        tokens = TokenLookup(session)
        inbox = None
        try:
            if cfg.extension.enabled:
                inbox = await start_inbox(Inbox(cfg, tokens, sender, store, dry=dry))
            cards = card_maker(session, cfg.alerts.video) if cfg.alerts.image_from else None
            mirror = discord_mirror(cfg, session, store, dry)
            bot = Bot(
                cfg, PumpFun(session, cfg.interval_s), tokens, Prices(session), sender, store, dry=dry, cards=cards,
                mirror=mirror,
            )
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
                print(f"Bot Telegram : @{await sender.me()}")
            else:
                sender = Console()
            callouts, _ = await PumpFun(session, cfg.interval_s).feed_new()
            if not callouts:
                print("Le flux des calls de pump.fun est vide pour l'instant.")
                return 1
            callout = callouts[0]
            token = await TokenLookup(session).lookup(callout.mint)
            text = "🧪 <b>Message de test</b> (call pris au hasard, pas une sélection)\n\n" + format_call(
                callout.user_name or "inconnu", callout, token, cfg.links, time.time()
            )
            message_id = await sender.send(text)
            if callout.price_usd:
                example = TrackedCall(
                    callout.id, callout.user_name or "inconnu", callout.mint, callout.symbol, callout.created_ts,
                    message_id, callout.mcap_usd, callout.price_usd, 0.0,
                )
                alert = "🧪 <b>Exemple d'alerte</b> (fictive : ce call n'a pas fait x2)\n\n" + format_milestone(
                    example, cfg.alerts.multiples[0], cfg.alerts.multiples[0], cfg.links, time.time()
                )
                await sender.send(alert, reply_to=message_id)
        except (SendError, ApiError) as e:
            print(f"Échec : {e}")
            return 1
    if cfg.telegram_ready:
        print(f"Envoyé : un call de test et un exemple d'alerte sont dans le channel {cfg.telegram_chat_id}.")
    else:
        print("Aperçu seulement : remplis TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID dans .env pour l'envoyer.")
    return 0


def show_callers(cfg: Config) -> int:
    if not cfg.db_path.exists():
        print("Le bot n'a pas encore tourné : la liste sera établie à son premier lancement.")
        return 1
    store = Store(cfg.db_path)
    try:
        good = store.good_callers()
        last = float(store.get("selection_ts") or 0)
    finally:
        store.close()
    print(f"{len(good)} bons callers. {rule_text(cfg.selection)}")
    if last:
        print(f"Dernière sélection terminée le {time.strftime('%d/%m à %H:%M', time.localtime(last))}.")
    else:
        print("Première sélection en cours : la liste se complète au fil des minutes.")
    for row in good:
        print(f"  {row.rank:>3}. {row.name:<24} {row.reason}")
    return 0


async def list_channels(cfg: Config) -> int:
    if not cfg.telegram_token:
        print("Remplis d'abord TELEGRAM_BOT_TOKEN dans .env")
        return 2
    async with aiohttp.ClientSession() as session:
        try:
            chats = await Telegram(session, cfg.telegram_token, "").seen_chats()
        except SendError as e:
            print(f"Échec : {e}")
            return 1
    if not chats:
        print(
            "Aucun channel vu. Ajoute le bot comme administrateur du channel, publie un message\n"
            "dans le channel, puis relance cette commande."
        )
        return 1
    print("Channels et groupes vus par le bot (valeur à mettre dans TELEGRAM_CHAT_ID) :")
    for chat in chats:
        print(f"  {chat['id']}   {chat.get('title') or ''}   ({chat.get('type')})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Calls des bons callers pump.fun vers Telegram")
    parser.add_argument("--config", default=None, help="chemin du fichier de configuration (défaut : config.toml)")
    parser.add_argument("--test", action="store_true", help="envoie un call de test pour vérifier le réglage")
    parser.add_argument("--callers", action="store_true", help="affiche la liste actuelle des bons callers")
    parser.add_argument("--channels", action="store_true", help="liste les channels vus par le bot Telegram")
    parser.add_argument("--card", action="store_true", help="fabrique un aperçu de l'image d'un call, sans l'envoyer")
    parser.add_argument("--video", action="store_true", help="fabrique un aperçu de la vidéo d'un call, sans l'envoyer")
    parser.add_argument("--console", action="store_true", help="affiche les messages au lieu de les envoyer")
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Erreur de configuration : {e}")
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

        lock = acquire_lock(cfg.db_path.with_name("bot.lock"))
        if lock is None:
            print("Le bot tourne déjà (une autre fenêtre est ouverte) : celle-ci ne fait rien.")
            return 1
        setup_logging(cfg.log_path)
        try:
            return asyncio.run(run_bot(cfg, args.console))
        except Exception:
            log.exception("Arrêt sur une erreur inattendue")
            return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
