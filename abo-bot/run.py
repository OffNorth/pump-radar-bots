"""
Garde l'entrée d'un groupe Telegram payant : essai gratuit, abonnement payé en SOL,
exclusion automatique de ceux qui ne paient pas.

Usage :
    python run.py            lance le bot (Ctrl+C pour l'arrêter)
    python run.py --check    vérifie le réglage (bot, groupe, droits, wallet) sans rien changer
"""

import argparse
import asyncio
import logging
import sys

import aiohttp

from abobot.bot import Bot, fmt_days, fmt_sol
from abobot.config import Config, ConfigError, load_config
from abobot.log import setup_logging
from abobot.solana import Rpc, RpcError
from abobot.store import Store
from abobot.telegram import Telegram, TelegramError

log = logging.getLogger("run")

SWEEP_S = 60.0


def acquire_lock(path):
    """Empêche deux bots de tourner en même temps : ils se voleraient les messages."""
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


def missing_rights(member: dict, chat_type: str) -> list[str]:
    """Droits d'administrateur qui manquent au bot pour faire son travail."""
    if member.get("status") != "administrator":
        return ["the bot is not an administrator"]
    missing = []
    if not member.get("can_restrict_members"):
        missing.append("ban users")
    if not member.get("can_invite_users"):
        missing.append("invite users by link")
    return missing


async def bot_rights(tg: Telegram, bot: Bot) -> list[str]:
    me = await tg.call("getMe")
    member = await tg.call("getChatMember", {"chat_id": bot.chat_id, "user_id": me["id"]})
    return missing_rights(member, bot.chat_type)


async def check(cfg: Config) -> int:
    ok = True
    async with aiohttp.ClientSession() as session:
        tg, rpc = Telegram(session, cfg.telegram_token), Rpc(session, cfg.rpc_url)
        bot = Bot(cfg, tg, rpc, None)
        try:
            await bot.setup()
            print(f"Bot        : @{bot.username}")
            print(f"Group      : {bot.chat_title} ({bot.chat_type}), {len(bot.admins)} exempt administrators")
            missing = await bot_rights(tg, bot)
            if missing:
                ok = False
                print("Rights     : MISSING: " + ", ".join(missing))
            else:
                print("Rights     : ban and invite, all good")
            if bot.public:
                ok = False
                print(f"Access     : PUBLIC (@ visible): everyone reads without paying. Make the {bot.place} private.")
        except TelegramError as e:
            ok = False
            print(f"Telegram   : FAILED: {e}")
        try:
            balance = await rpc.balance(cfg.wallet)
            print(f"Wallet     : {cfg.wallet} ({fmt_sol(balance)} SOL)")
        except RpcError as e:
            ok = False
            print(f"Wallet     : FAILED: {e}")
    print(f"Trial      : {fmt_days(cfg.trial_days)}" if cfg.trial_days else "Trial      : none")
    for plan in cfg.plans:
        print(f"Plan       : {plan.label} = {fmt_sol(plan.lamports)} SOL ({fmt_days(plan.days)})")
    print("\nAll set: run start.bat." if ok else "\nFix this before starting the bot.")
    return 0 if ok else 1


async def poll_updates(bot: Bot, tg: Telegram, store: Store):
    offset = int(store.get("update_offset") or 0)
    while True:
        try:
            updates = await tg.updates(offset)
        except TelegramError as e:
            if e.bad_token:
                raise
            if e.conflict:
                log.warning("Another program is reading this bot's messages (channels.bat of the calls bot?): retrying in 15 s")
            else:
                log.warning("Reading messages: %s", e)
            await asyncio.sleep(15 if e.conflict else 5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            try:
                await bot.handle(update)
            except Exception:
                log.exception("Message not processed")
            store.set("update_offset", str(offset))


async def every(seconds: float, what: str, action):
    while True:
        try:
            await action()
        except (RpcError, TelegramError) as e:
            log.warning("%s : %s", what, e)
        except Exception:
            log.exception("%s : erreur inattendue", what)
        await asyncio.sleep(seconds)


async def run_bot(cfg: Config) -> int:
    store = Store(cfg.db_path)
    try:
        async with aiohttp.ClientSession() as session:
            tg, rpc = Telegram(session, cfg.telegram_token), Rpc(session, cfg.rpc_url)
            bot = Bot(cfg, tg, rpc, store)
            try:
                await bot.setup()
                missing = await bot_rights(tg, bot)
            except TelegramError as e:
                log.error("Cannot start: %s. Run verifier.bat for details.", e)
                return 2
            if missing:
                log.error("The bot is missing rights in the group: %s", ", ".join(missing))
            if bot.public:
                log.error("The %s is public: everyone can read it without paying. Make it private.", bot.place)
            log.info(
                "@%s guards \"%s\": trial of %s, %d plan(s), %d exempt administrators",
                bot.username, bot.chat_title, fmt_days(cfg.trial_days), len(cfg.plans), len(bot.admins),
            )
            await asyncio.gather(
                poll_updates(bot, tg, store),
                every(SWEEP_S, "Access sweep", bot.sweep),
                every(cfg.check_s, "Payment reading", bot.check_payments),
            )
    finally:
        store.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Gatekeeper of a paid Telegram group")
    parser.add_argument("--config", default=None, help="path to the configuration file (default: config.toml)")
    parser.add_argument("--check", action="store_true", help="check the setup without changing anything")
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
        if args.check:
            return asyncio.run(check(cfg))
        lock = acquire_lock(cfg.db_path.with_name("bot.lock"))
        if lock is None:
            print("The bot is already running (another window is open): this one does nothing.")
            return 1
        setup_logging(cfg.log_path)
        try:
            return asyncio.run(run_bot(cfg))
        except Exception:
            log.exception("Stopped on an unexpected error")
            return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
