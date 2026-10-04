# Bots Telegram « Pump Radar »

Deux bots qui tournent ensemble sur le même channel Telegram privé.

| Dossier | Rôle |
|---|---|
| [pumpfun-calls-bot](pumpfun-calls-bot) | Sélectionne les bons callers de pump.fun, relaie leurs calls dans le channel et alerte à x2, x5, x10, x20 |
| [abo-bot](abo-bot) | Garde l'entrée du channel : 7 jours d'essai gratuit, abonnement payé en SOL, exclusion de ceux qui ne paient pas |

Chaque dossier a son README, son `config.toml` et son `start.bat`.

Ne sont pas dans le dépôt, et sont à refaire sur une nouvelle machine : les fichiers `.env` (token du bot, identifiant du channel), les dossiers `data/` (bases SQLite, journaux) et `venv/`.
