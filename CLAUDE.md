# CLAUDE.md : guide pour Claude (et pour les humains) sur ce dépôt

Ce fichier est lu automatiquement par Claude Code au démarrage d'une session dans ce dossier.
Il est partagé : Valentin et son associé travaillent chacun avec leur propre Claude, et ce
fichier est ce qui leur donne le même contexte. Mets-le à jour quand le projet change.

## Le projet

Deux bots Telegram « Pump Radar » qui tournent ensemble sur le même channel privé :

| Dossier | Rôle |
|---|---|
| `pumpfun-calls-bot/` | Sélectionne les bons callers de pump.fun (classement public, critère « x2 »), relaie leurs calls dans le channel, alerte à x2 / x5 / x10 / x20. Contient aussi l'extension Chrome « Calls Scanner » (`extension/`) qui lit J7Tracker. |
| `abo-bot/` | Portier du channel payant : 7 jours d'essai, abonnement payé en SOL, exclusion automatique des non-payeurs. |

Chaque dossier a son `README.md`, son `config.toml`, son `.env.example` et son `start.bat`.
Les READMEs sont la référence fonctionnelle : les lire avant de modifier le comportement.

## Règles à ne jamais enfreindre

- **Aucun secret dans Git.** `.env` (token Telegram, identifiant du channel), `data/` (bases SQLite,
  journaux) et `venv/` sont ignorés. Ne jamais les committer, ni les afficher, ni les copier dans un
  message, un commit ou une issue. Si un token a fuité, il faut le régénérer chez @BotFather.
- **Le dépôt est privé** et ne contient que les deux bots (le `.gitignore` racine ignore tout le reste).
  N'y ajoute pas d'autre projet.
- **Ces bots ne tradent rien.** `pumpfun-calls-bot` ne fait que lire des données publiques et écrire
  dans le channel : pas de wallet, pas d'achat. `abo-bot` ne fait que lire la blockchain pour valider
  les paiements reçus sur un wallet d'abonnement. Aucune clé privée Solana n'a sa place dans ce code.
- **Pas de rate limit cassé.** Les API publiques (pump.fun, DexScreener, Solana RPC) ont des limites ;
  le code les respecte avec des délais. Ne pas réduire les délais de `config.toml` sans vérifier.

## Structure

```
pumpfun-calls-bot/
  run.py            point d'entrée (options : --test, --channels)
  callsbot/         bot.py (boucle principale), pumpfun.py (API pump.fun), selection.py (critère x2),
                    inbox.py (messages de l'extension), market.py / prices.py (prix), card.py (image),
                    message.py (textes Telegram), store.py (SQLite), telegram.py, tokens.py, config.py
  extension/        extension Chrome (scanner.js, content.js, background.js, popup)
  tests/            tests unittest + extension/tests/scanner.test.js
abo-bot/
  run.py            point d'entrée (option : --check)
  abobot/           bot.py (logique), solana.py (lecture des paiements), store.py (SQLite),
                    telegram.py, config.py
  tests/
```

## Commandes (Windows, Python 3.11+)

- Lancer un bot : double-clic sur `start.bat` (crée `venv` au premier lancement).
- Vérifier le réglage sans rien changer : `abo-bot/verifier.bat`, `pumpfun-calls-bot/tester.bat`.
- Tests, depuis le dossier du bot concerné :
  `venv\Scripts\python.exe -m unittest discover -s tests -t .`
- Dépendances : `aiohttp` (les deux bots), `Pillow` (images de `pumpfun-calls-bot`).

## Conventions de code

- Commenter le code : chaque constante, chaque champ de `config.toml` (rôle, unité, effet, limites).
  Le but est que chacun puisse modifier les réglages à la main sans aide.
- Les réglages passent par `config.toml`, pas par des valeurs codées en dur.
- Toute modification de logique s'accompagne d'un test dans `tests/` ; lancer les tests avant de committer.
- Textes de l'interface et du channel en français.

## Travailler à deux sans se marcher dessus

1. `git pull` avant de commencer à travailler.
2. Une branche par personne ou par sujet (`valentin/nom-du-sujet`, `associe/nom-du-sujet`),
   fusion dans `main` par pull request relue par l'autre.
3. `git add <fichiers précis>`, jamais `git add .` à l'aveugle (risque d'embarquer un secret).
4. Message de commit court, en français, qui dit le « pourquoi ».
5. `git push` en finissant, et note l'état dans la section « Journal » ci-dessous.
6. **Chaque modification s'explique dans `CHANGEMENTS.md`**, dans le même commit : ce qui change, pourquoi, comment
   l'activer et l'annuler, ce qu'il faut surveiller, ce qui a été vérifié ou non. Ce fichier est écrit pour l'autre personne,
   qui n'a pas vu la modification : pas de jargon inutile, entrée la plus récente en haut. Claude doit le faire sans qu'on
   le lui demande, et dire clairement dans l'entrée ce qui n'a pas été testé en conditions réelles.
7. Les conversations Claude ne se synchronisent pas : ce qui doit être partagé (décisions, pièges
   découverts, état d'avancement) s'écrit ici, dans le dépôt.

## Journal des décisions et pièges (à compléter à chaque session)

- 2026-10-04 : `CLAUDE.md` créé. Critère de sélection des callers : au moins 5 calls sur 7 jours et
  un pourcentage de calls à x2 au-dessus du seuil `min_x2_pct` de `pumpfun-calls-bot/config.toml`.
  Piège connu : « x2 » veut dire que le prix a TOUCHÉ x2 après le call (plus haut atteint), pas un gain
  encaissable, et un caller très suivi fait monter le prix par son call lui-même.
