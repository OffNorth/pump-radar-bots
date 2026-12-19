# CHANGEMENTS : tout ce qui a été modifié sur le projet, expliqué

Ce fichier est écrit pour la personne qui n'a pas fait la modification : tu y trouves **ce qui a changé,
pourquoi, comment l'activer, comment l'annuler, et ce qu'il faut surveiller**. Les plus récents sont en haut.
Chaque modification du projet (par un humain ou par un Claude) ajoute une entrée ici, dans le même commit.

## Comment relire et fusionner une modification (rappel rapide)

Les modifications arrivent sur une **branche**, pas directement sur `main`. Rien ne change chez toi tant que
tu ne fusionnes pas.

1. Ouvre le lien de la *pull request* (donné dans l'entrée). Onglet **Files changed** : tu vois ligne par ligne ce qui change.
2. Si ça te va : **Merge pull request**. Sinon, écris un commentaire dessus, ou refuse-la : `main` n'est pas touché.
3. Chez toi, après une fusion : `git checkout main` puis `git pull`.
4. Pour **tester avant de fusionner** : `git fetch` puis `git checkout nom-de-la-branche`, et lance les tests du bot concerné
   (`venv\Scripts\python.exe -m unittest discover -s tests -t .` dans le dossier du bot).
5. Pour **annuler une modification déjà fusionnée** : sur GitHub, ouvre la pull request fusionnée et clique **Revert**.
   Ça crée une nouvelle pull request qui défait tout proprement.

Pour une modification de `config.toml`, le plus simple pour revenir en arrière est de remettre la valeur d'origine
(indiquée dans chaque entrée) et de relancer le bot.

---

## 2026-12-19 : le filtre « migrés seulement » est coupé (`[polling] only_migrated = false`)

**Ce qui change.** Le bot des calls relaie de nouveau tous les calls des bons callers, y compris ceux de tokens encore
sur la bonding curve. Le code du filtre reste (entrée du 17 décembre plus bas) ; seul le réglage change.

**Pourquoi.** zig a demandé quelle stratégie de copy-trade serait la plus rentable pour `calls-trader-bot`. Simulation
sur 1 072 calls relayés (3 octobre - 18 décembre 2026), bougies 1 min de pump.fun **tokens morts compris**, prix d'achat
recalés sur les vrais achats du bot de copy-trade (la simulation brute achetait 10 à 15 % trop bas), frais et glissements
mesurés. Choix sur les 60 % les plus anciens, vérification sur les 40 % suivants (gain moyen par call) :
- meilleure stratégie sur tous les calls (creux 10 % / 5 min, pas de TP, suiveur −20 % dès ×1,3, SL −40 %, 15 min max) :
  +8,6 % puis +14,3 % ; sur les calls encore sur la courbe : +23,9 % puis +26,4 % ; sur les migrés : −3,8 % puis +9,9 %.
- règles d'avant du bot de copy-trade, mêmes calls : −7,5 % puis −4,3 % (réel mesuré : −6,6 %, la simulation colle).
Le filtre retirait donc les calls les plus rentables à copier.

**Pour annuler.** `only_migrated = true` dans `[polling]` de `config.toml`, puis relancer le bot.

**À surveiller / non vérifié.** Ce sont des simulations (bougies d'une minute ; le suiveur peut être un peu flatté par des
pics très brefs) ; les résultats réels du bot de copy-trade avec ces réglages restent à regarder après quelques dizaines
de trades. Le channel reçoit de nouveau environ 4 calls de plus sur 10.

## 2026-12-17 : ne relayer que les calls de tokens déjà migrés (`[polling] only_migrated`, activé)

**Ce qui change.** Demande de zig : n'envoyer dans le channel que les calls dont le token a déjà quitté la bonding curve
de pump.fun au moment de l'envoi. Les autres sont notés en base avec le statut `non_migre` et ne partent jamais, même
si le token migre ensuite. Le stade vient de la fiche du token déjà demandée pour chaque call : Jupiter (`graduatedAt`),
sinon DexScreener (un token pump.fun qui n'a que sa paire `pumpfun` est encore sur la courbe ; dès qu'il a une autre paire,
`pumpswap`, `raydium`, `meteora`…, il est migré). La fiche DexScreener donne donc maintenant aussi le stade, qui s'affiche
dans le message (« Migrated »). **Stade inconnu** (pas de fiche, fiche plus lente que `lookup_timeout_s`, token d'un autre
launchpad que la fiche ne décrit pas) : **pas envoyé**, pour ne jamais laisser passer un token sur la courbe par erreur.

**Ce que ça retire, mesuré** sur les 200 derniers calls relayés (20 octobre - 17 décembre 2026), stade au moment du call
lu chez Jupiter : 118 tokens déjà migrés (40 % ont touché x2, 11 % x5, market cap médiane 83 K$), 79 encore sur la courbe
(58 % à x2, 18 % x5, 19 K$), 3 inconnus. Environ **4 calls sur 10 ne partiront plus**, et ce sont ceux qui touchent x2 le plus
souvent. Attention à la lecture : un x2 « touché » sur la courbe, à 19 K$, est plus facile à toucher et plus dur à encaisser
qu'à 83 K$ ; ces chiffres ne disent pas lequel des deux rapporte le plus à un abonné.

**Activer / annuler.** `pumpfun-calls-bot/config.toml`, section `[polling]` : `only_migrated = true` (réglage actuel) ou
`false` pour tout relayer comme avant. Redémarrer le bot.

**À surveiller.** Le journal dit pour chaque call écarté « not sent (still on the bonding curve …) » ou « (stage unknown …) ».
Si « stage unknown » revient souvent, c'est que la fiche arrive trop tard : monter `lookup_timeout_s`. Les statistiques
(`/stats`, x2 habituel, baisse avant x2) ne comptent que les calls envoyés : elles vont peu à peu ne refléter que les migrés.

**Vérifié.** 8 tests (`tests/test_migrated.py`), 332 tests du bot et 70 d'abo-bot réussis ; noms des paires DexScreener
comparés au stade Jupiter sur 12 tokens réels. **Non vérifié :** un vrai call écarté puis un vrai call migré relayé par le bot en marche.

---

## 2026-12-17 : analyse de chaque call par un agent IA sur WhatsApp (`[agent]`, désactivée par défaut)

**Ce qui change.** Demande de zig : brancher l'agent IA de Paff4 (OffNorth/Paff4) sur les calls, avec ses réponses **dans le
channel payant**. Chaque call relayé est posé à l'agent sur WhatsApp, et sa réponse est publiée **en réponse au message du call** :
« 🤖 AI take on $SYMBOL », le texte de l'agent, puis « Automatic AI opinion, not financial advice. ».
- `callsbot/agent.py` (nouveau) : la file des questions (`AgentDesk`). `Bot.poll_feed` y met chaque call **après** son envoi
  Telegram (`Bot.ask_agent`, aucun réseau, une erreur n'arrête jamais le relais).
- `callsbot/inbox.py` : trois adresses sur la boîte de réception locale (127.0.0.1:8790, mêmes protections que pour l'extension J7) :
  `GET /agent/next` (l'extension prend une question), `POST /agent/reply` (elle rend la réponse, le bot la publie),
  `POST /agent/fail`.
- `whatsapp-agent/` (nouveau) : extension Chrome qui tape la question dans WhatsApp Web et lit la réponse. La partie WhatsApp est
  celle de Paff4 ; l'écoute des migrations et l'envoi Telegram de Paff4 sont retirés. **Le token Telegram n'est jamais dans
  l'extension** : c'est le bot qui publie. Mode d'emploi : `whatsapp-agent/README.md`.

**Pourquoi ces choix.**
- Le call n'attend jamais l'agent (il répond en 10 à 90 s) : la vitesse du relais reste la même.
- Règle 5 : le bot ne peut pas vérifier ce que dit l'agent. La réponse est donc toujours présentée comme un avis d'IA, avec une
  mention fixe qu'aucun réglage ne retire, et coupée à `max_chars` (1 500) caractères. Le texte est échappé (pas de HTML de l'agent).
- Une réponse n'est publiée qu'une fois, et seulement pour une question que le bot a lui-même posée.

**Activer.** `config.toml`, `[agent] enabled = true` (il faut aussi `[extension] enabled = true`), relancer le bot, charger
`whatsapp-agent/` dans Chrome, garder WhatsApp Web ouvert et connecté, écrire le contact de l'agent dans la fenêtre de l'extension.
La question se règle dans `[agent] template` (variables `{name} {symbol} {mint} {mcap} {caller} {dex} {pump}`, `{mint}` obligatoire) ;
par défaut elle demande une réponse **en anglais**, comme le reste du channel. Autres réglages : `max_age_min` (5), `max_per_hour` (30).

**Annuler.** `[agent] enabled = false` et relancer le bot : plus rien n'est posé ni publié.

**À surveiller.** Le ton des réponses de l'agent dans le channel (promesses de gain = à corriger dans les consignes de l'agent) ;
qu'il réponde dans les 90 s ; WhatsApp Web peut changer sa page (l'extension ne trouve alors plus la zone de texte, l'erreur
s'affiche dans sa fenêtre) ; un compte WhatsApp qui envoie ~20 messages automatiques par heure.

**Faux call d'essai.** `POST http://127.0.0.1:8790/agent/test` avec `{"mint": "<adresse d'un token>"}` (depuis ce PC seulement) :
la question passe avant les vrais calls et suit tout le chemin, mais la réponse va **dans le journal du bot, jamais dans le channel**
(un faux call devant les abonnés serait une fausse information).

**Page de WhatsApp Web du 17 décembre 2026.** Les repères de Paff4 ne marchaient plus : les identifiants de messages (`data-id`)
n'ont plus le préfixe `true_` / `false_` et la classe `message-in` a disparu. L'extension prend donc comme réponse tout message
apparu après l'envoi qui n'est pas à nous (queue `tail-out`, icône d'envoi) et qui n'est pas la question elle-même ; le texte est lu
dans le bloc `data-pre-plain-text` (tous les paragraphes, l'heure retirée). Quand aucune réponse n'est trouvée, l'extension envoie
au bot un aperçu des derniers messages (`data/extension-apercu.html`, sur ce PC) pour régler la lecture la prochaine fois.

**Vérifié.** 27 tests (`tests/test_agent.py`), 324 tests du bot réussis. Essai réel le 17 décembre 2026 avec le faux call : l'extension
a posé la question à l'agent dans le vrai WhatsApp Web et rendu sa réponse au bot 22 s plus tard (titre et réponse complète, rien publié).
**Non vérifié :** une réponse publiée dans le vrai channel sous un vrai call.

---

## 2026-12-17 : abo-bot lit de nouveau les paiements (transactions Solana « version 1 »)

**Ce qui change.** `abo-bot/abobot/solana.py` demande au RPC les transactions jusqu'à la version 1 (`MAX_TX_VERSION`), au lieu de 0.

**Pourquoi.** Solana a ajouté un format de transaction « version 1 ». Avec 0, le RPC refuse de donner ces transactions
(« Transaction version (1) is not supported ») et la lecture des paiements **bloque dessus** : plus aucun paiement suivant n'est lu.
Vu au relancement du 17 décembre 2026 : trois envois sortants du wallet du 28 octobre (≈ 0,002 SOL chacun) étaient de version 1.
Lues à la main ce jour-là : même forme que les autres (`accountKeys`, `loadedAddresses`, `preBalances` / `postBalances`), avec
un champ `transactionConfig` en plus que le bot ignore. Donc la lecture du bot n'a pas eu à changer.

**Annuler.** Remettre `MAX_TX_VERSION = 0` (déconseillé : la lecture rebloquerait à la prochaine transaction de version 1).

**Vérifié.** Tests (`tests/test_solana.py`, 70 tests d'abo-bot réussis). Bot relancé : la lecture a repris et a passé les transactions
du 28 octobre. **Non vérifié :** un vrai paiement d'abonné envoyé en version 1 (aucun n'a été vu).

**À surveiller.** Le RPC public renvoie des erreurs 429 si on le sollicite beaucoup ; le bot réessaie seul.

---

## 2026-10-12 : scan manuel des callers depuis Telegram (commande `/scan`)

- **Branche :** `zig/scan-manuel` (partie de `zig/fusion-octobre`). **Auteur :** zig, avec Claude. **Bots concernés :** les deux.
- **Pourquoi :** la liste des bons callers n'était refaite que toutes les `refresh_hours` heures. zig voulait pouvoir la relancer à la main, depuis le bot.
- **Ce qui change :** un administrateur écrit `/scan` au bot, en privé (`/scanner` marche aussi). Le bot répond que le scan est demandé ; le bot des calls relit
  le classement et rejuge chaque caller (25 à 50 minutes), annonce les entrées et sorties comme d'habitude (➕ / ➖), puis envoie **un bilan de la liste à la fin**
  (au même endroit que les annonces : `[selection] announce`). Les calls continuent d'être relayés pendant ce temps.
- **Comment ça marche :** c'est `abo-bot` qui lit les messages privés, et il n'a pas le droit d'écrire dans la base du bot des calls. Il pose donc un fichier,
  `pumpfun-calls-bot/data/scan.request`. Le bot des calls le voit à son tour suivant, le supprime (une demande = un scan) et démarre la sélection.
  Une demande pendant une sélection déjà en cours ne la relance pas : c'est elle qui y répond. Si le classement ne peut pas être lu, la demande reste et est retentée.
- **Aucune requête de plus par minute :** le scan passe par le même point que tout le reste (`interval_s`, 7,5 s au moins). Il ne peut pas provoquer de blocage
  de pump.fun par lui-même. Lancer `/scan` dix fois de suite ne lance qu'un scan.
- **À la main, sans Telegram :** créer un fichier vide `scan.request` dans `pumpfun-calls-bot/data/` fait la même chose.
- **Annuler :** supprimer le fichier `scan.request` s'il attend encore ; sinon, « Revert » de la pull request.
- **Si le bot des calls est arrêté :** la demande attend ; un second `/scan` plus de 2 minutes après le dit. Le scan part au redémarrage.
- **Vérifié :** tests (297 pour `pumpfun-calls-bot`, 68 pour `abo-bot`).

---

## 2026-10-12 : fusion du canal direct, du second avis des paliers et des chances par call

- **Branche :** `zig/fusion-octobre` = `zig/flux-direct` + `zig/garde-fou-prix` + `valentin/score-chances`. **Auteur :** zig, avec Claude.
- **Pourquoi :** trois sujets attendaient chacun sur sa branche, deux d'entre eux seulement sur le PC de zig. Les réunir évite que chacun travaille sur une base différente.
- **Conflits résolus** (ajouts des deux côtés, tout est gardé) : `CHANGEMENTS.md`, `CLAUDE.md`, `callsbot/bot.py`, `tests/test_bot.py`.
- **Deux changements faits à la branche de Valentin pendant la fusion :**
  1. **La ligne 🎲 et ses messages de journal sont en anglais**, comme tous les textes visibles depuis le 6 octobre (la branche partait d'avant) :
     `🎲 Odds for this call: ×5 ≈ 24% · ×10 ≈ 11% · ×20 ≈ 4% (estimate from 331 past calls, not a promise)`.
  2. **`[message] odds` est désactivé par défaut** (il était activé). Raisons : la ligne n'a jamais été vue dans le vrai channel ; le modèle départage peu les calls
     (AUC 0,63 pour x5, 0,5 = hasard ; 20 x10 et 7 x20 seulement au départ) ; un pourcentage affiché sera lu comme une prédiction, même avec « not a promise ».
     **À décider entre zig et Valentin.** Pour l'allumer : `odds = true` dans `[message]` de `pumpfun-calls-bot/config.toml`, puis relancer le bot
     (à essayer d'abord avec `start.bat --console`). **Attention :** éteinte, l'option n'enregistre pas les critères des calls, donc le bot ne s'étalonne pas.
- **Actif dès le redémarrage du bot :** le canal direct (`[live] enabled = true`) et le second avis avant un palier (`[alerts] confirm_ratio`). Les 4 colonnes
  `odds_*` sont ajoutées toutes seules à `data/callers.db` au démarrage, sans effet tant que l'option est éteinte.
- **Vérifié :** les deux suites de tests après chaque fusion (291 tests pour `pumpfun-calls-bot`, 65 pour `abo-bot`).
- **PAS vérifié :** aucun essai réel après la fusion (ni Telegram, ni pump.fun, ni canal direct) ; les trois sujets n'ont jamais tourné ensemble en vrai ;
  la ligne 🎲 n'a jamais été affichée dans Telegram. Les points « non vérifié » de chaque entrée ci-dessous restent valables.

---

## 2026-10-12 : `pumpfun-calls-bot` : chances de x5, x10 et x20 de CHAQUE call, qui s'étalonnent toutes seules

- **Mise à jour du 12/10 (fusion, voir l'entrée au-dessus) :** ligne traduite en anglais et **désactivée par défaut** ; la branche a bien été poussée.
- **Branche :** `valentin/score-chances`, posée sur `valentin/dip-par-caller` (elle-même sur les branches précédentes). Pull request à ouvrir après accord de
  Valentin : **rien n'est poussé ni fusionné** à l'heure où ceci est écrit.
- **Auteur :** Valentin, avec Claude.
- **État :** prêt à relire, tests passés (214 pour `pumpfun-calls-bot`, 60 pour `abo-bot`). **Activé par défaut** (`[message] odds = true`) : le prochain call relayé
  portera la ligne. **Jamais essayé avec un vrai Telegram** : la mise en forme dans le channel n'a pas été vue.

### Pourquoi
Sur les 8 premiers jours du channel (export du 12/10/2026, 331 tokens), 59 % des calls relayés ont fait x2, mais seulement 15 % x5, 6 % x10 et 2 % x20. Valentin voulait
**un pourcentage pour chaque call** (« ce call a 24 % de faire x5 »), pas un taux moyen du bot. Les taux dépendent du call : plus le token est petit et jeune au moment
du call, plus il a de chances de monter fort.

### Ce qui change
Sous les lignes du temps pour faire x2 et de la baisse avant le x2, une ligne de plus, propre à ce call :
`🎲 Chances de ce call : ×5 ≈ 24 % · ×10 ≈ 11 % · ×20 ≈ 4 % (estimation sur 331 calls passés, pas une promesse)`

Comment c'est calculé (`callsbot/odds.py`, une régression logistique : une somme pondérée de 5 critères transformée en pourcentage) :
- **5 critères, tous connus à l'envoi :** market cap au call, stade (courbe pump.fun ou migré), % de x2 du caller sur 7 jours, nombre de détenteurs, liquidité. Un critère inconnu
  (fiche du token trop lente, compte épinglé sans statistiques) est **neutre** : il prend la valeur moyenne et ne pousse ni vers le haut ni vers le bas.
- **x5 et x10** ont chacun leurs poids. **x20** (7 cas seulement) est déduit de x10 : chance de x10 × part des x10 qui font aussi x20 (comptée, et mise à jour avec les calls du bot).
- **Poids de départ :** appris sur les 331 tokens du channel. Mesuré en validation croisée (5 plis, 3 tirages) : il bat la table « stade × market cap » (x5 : log-loss 0,414 contre 0,428 ;
  x10 : 0,217 contre 0,219) et le taux unique (0,433 ; 0,231). **La capacité à départager les calls reste modeste** : AUC 0,63 pour x5 et 0,72 pour x10 (0,5 = hasard).
  Dans les 331 calls, les chances annoncées pour x5 vont de 3 % à 33 % (médiane 15 %) ; par quart de chance annoncée, le taux réel suit (annoncé 8 / 13 / 17 / 24 %, réel 4 / 15 / 18 / 25 %,
  mesuré sur les mêmes données que l'apprentissage : optimiste, la validation croisée est la mesure honnête).

### S'étalonner tout seul
Toutes les `[odds] refit_hours` heures (6 par défaut), le bot reprend **ses propres calls relayés** (mûrs : plus de `mature_hours` heures, prix relevé au moins une fois, un seul call par
token), regarde lesquels ont vraiment fait x5 / x10 / x20 et **refait les poids**. Les poids de départ ne disparaissent pas d'un coup : ils pèsent `prior_weight` (150) calls fictifs, de moins en
moins face à l'histoire du bot qui grossit chaque jour. Avant `min_calls` (40) calls propres mûrs, rien ne change. Le calcul tourne dans un fil à part (0,2 s pour 331 calls, 1,8 s pour 3 000) :
il ne retarde ni les calls ni les alertes. Le modèle étalonné est gardé dans `meta` (clé `odds_model`) et **survit à un redémarrage** ; l'étalonnage échoué ou non fini garde le modèle en cours.
Chaque call garde ses critères et les trois chances annoncées (colonnes `odds_feat` en JSON, `odds_p5`, `odds_p10`, `odds_p20` de `calls`, ajoutées toutes seules aux bases existantes) ; le résultat
réel est déjà là (`max_multiple`).

### Comment l'activer, l'annuler, le régler
- **Éteindre :** `[message] odds = false` dans `config.toml`, puis relancer le bot (plus de ligne, plus d'enregistrement, plus d'étalonnage). Les colonnes ajoutées restent, sans effet.
- **Repartir des poids de départ :** `DELETE FROM meta WHERE key = 'odds_model'` dans `data/callers.db` (bot arrêté), puis relancer.
- **Réglages `[odds]` :** `prior_weight` (1 à 100000, défaut 150 : plus haut = le bot suit ses données plus lentement), `mature_hours` (1 à 720, défaut 24), `min_calls` (5 à 100000, défaut 40),
  `refit_hours` (1 à 168, défaut 6).
- **Tout annuler :** sur GitHub, **Revert** de la pull request.

### Ce qu'il faut savoir et surveiller
- **Ce n'est pas une promesse ni un conseil.** « ×5 » = le prix a touché 5 fois son prix au call à un moment (prix DexScreener relevé toutes les 30 s), pas un gain encaissable. Le texte le dit.
  Règle 5 de `CLAUDE.md` : aucun chiffre inventé, tout est mesuré, et le nombre de calls derrière le modèle est affiché.
- **Données de départ minces** : un seul channel, des callers déjà sélectionnés, 8 jours. x10 = 20 cas et x20 = 7 cas : ces pourcentages sont très incertains. Les critères sont liés entre eux
  (petit = jeune = peu de détenteurs = courbe) : on ne sait pas lequel compte vraiment.
- **Une erreur dans ce calcul ne bloque jamais un call** : la ligne est omise et l'erreur va dans le journal (`Chances de x5 / x10 / x20 non calculées pour …`).
- **Un bug trouvé et corrigé en test** : avec un rappel très fort vers le départ, la descente divergeait (poids de l'ordre de 1e134). Le pas est maintenant réduit en proportion, et un modèle non fini
  n'est jamais gardé.
- **À mesurer dans quelques semaines** : comparer les chances annoncées au taux réel, par tranche :
  `SELECT ROUND(odds_p5, 1) AS annonce, COUNT(*) AS n, AVG(max_multiple >= 5) AS reel FROM calls WHERE odds_feat IS NOT NULL AND checked_ts IS NOT NULL GROUP BY 1 ORDER BY 1`.
  Un écart durable dit que les chiffres de départ ne tiennent plus : baisser `prior_weight` pour que le bot suive plus vite ses données.
- **Non vérifié** : l'affichage réel dans Telegram ; la tenue du modèle au-delà des 8 jours de départ ; l'étalonnage sur de vrais calls du bot (testé avec des calls fabriqués et avec les 331 calls
  du channel : les poids refaits restent proches du départ, comme attendu).

---

## 2026-10-10 : canal direct de pump.fun, pour relayer un call sans attendre le tour du relevé

- **Branche :** `zig/flux-direct` (partie de `zig/textes-anglais`). **Auteur :** zig, avec Claude.
- **La demande de zig :** relever pump.fun toutes les 1 à 2 secondes. **Ce n'est pas possible en baissant
  `interval_s`** : à 5 s pump.fun bloque en 80 secondes, pour 10 minutes (CLAUDE.md §6). L'intervalle de 7,5 s
  ne change pas et aucune requête n'est faite en plus.
- **Ce qui a été trouvé :** le site pump.fun pousse lui-même la tête du flux des calls (les 25 plus récents)
  sur un canal temps réel, celui de ses visiteurs. L'écouter ne coûte aucune requête. Mesuré le 10 octobre
  vers 22 h 46 UTC, sur 36 calls : un call y paraît **1,1 s** après sa publication (90 % sous 1,75 s), contre
  4 s de médiane pour le relevé (202 calls du journal).
- **Le défaut du canal :** il donne le token d'un call, pas son auteur, et demander l'auteur coûterait une
  requête par call (il y en a un par seconde sur le site). Le bot regarde donc **sur la blockchain** (RPC
  public, lecture seule, aucune clé) si un caller suivi détient ce token : un call n'existe que si son auteur
  détient le token, et sur les 439 calls relayés le wallet du call était toujours celui du classement.
  Si oui, le bot **relève le flux tout de suite** au lieu d'attendre son tour. C'est toujours le flux qui dit
  l'auteur et qui fait relayer : une fausse alerte ne coûte qu'un relevé fait plus tôt, jamais un message faux.
- **LA MAUVAISE SURPRISE, à lire avant d'en attendre quelque chose : le rythme du canal change.** Une heure après
  la première mesure, il n'envoyait plus qu'un message **toutes les 15 secondes exactement** (et rien du tout
  pendant 8 minutes entre-temps) : un call y attend alors 7,6 s de médiane, **plus que le relevé**. Écouté 15
  minutes de suite : 15 s tout du long. Ni une requête au flux ni la page du site ne le réveillent : c'est
  pump.fun qui règle ce rythme. **On ne sait pas quelle part du temps il est rapide.**
- **Ce que fait le bot du coup :** il ne se fie au canal que lorsqu'il est rapide (dernier message de moins de
  6 s, et les 3 derniers messages n'annonçaient que des calls de moins de 5 s : `fast()` dans `live.py`).
  - *Canal rapide* : le flux est relevé à l'instant d'un call attendu, et sinon toutes les `idle_s` (20 s) en
    filet. Comme aucune requête n'est partie depuis un moment, celle du call part sans attendre. Estimation,
    **pas une mesure** : environ 2 s au lieu de 4 pour la majorité des calls ; un call qui tombe juste après
    un relevé attend encore jusqu'à 7,5 s. Pendant le jugement de la liste, les statistiques passent à une
    requête toutes les 30 s (100 callers : 50 minutes au lieu de 37).
  - *Canal lent, muet, ou en panne* : **rien ne change par rapport à avant**, relevé toutes les 7,5 s.
  - Un call que le canal aurait manqué en régime rapide n'est vu qu'au relevé de fond : jusqu'à 20 s d'attente.
    C'est le prix du réglage ; `idle_s` plus court réduit cette attente et le gain avec.
- **Fichiers :** `callsbot/live.py` (connexion au canal, lecture des messages, jugement du rythme),
  `callsbot/holders.py` (adresse du compte de tokens d'un wallet, requête groupée au RPC), `bot.py` (`on_head`,
  `wait_turn`, `turn_due`, et `poll_feed` qui accepte un call attendu même s'il paraît sous un call plus récent),
  `store.py` (`called`), `pumpfun.py` (`live_subject`), `config.py` et `config.toml` (`[live]`), `run.py`
  (`--live`), `live.bat`, tests `test_live.py`, `test_holders.py` et `LiveTest` dans `test_bot.py`.
- **Accès non officiel, à savoir :** le bot se connecte comme un visiteur anonyme du site. Les réglages de
  connexion (adresse du serveur, identifiants communs à tous les visiteurs) sont lus dans la page d'accueil de
  pump.fun à chaque démarrage : **rien n'est écrit dans Git ni dans `.env`, et ils ne paraissent dans aucun
  journal**. Le code du site annonce un passage à un accès par compte : ce jour-là le canal se taira pour nous
  et le bot continuera avec le relevé (une ligne « Live channel down » dans le journal).
- **Activer / annuler :** `[live] enabled = true` dans `config.toml` (c'est le cas sur cette branche, à la
  demande de zig), `false` pour revenir au relevé seul ; relancer le bot. Sans section `[live]`, c'est désactivé.
- **À surveiller dans le journal :**
  - chaque heure : `Live channel: fast for N min of the last hour; since launch X calls relayed through it` ;
    si N reste à 0 plusieurs jours, le canal ne sert à rien et autant le désactiver ;
  - les calls passés par lui : `sent 1.6 s after it was published (live channel)` (le délai est maintenant
    écrit au dixième de seconde) ;
  - `Live channel down: …` : panne ou accès fermé, le relevé continue ;
  - `cannot tell who holds the new tokens` : le RPC public ne répond pas ; le bot relève alors au rythme d'avant.
    Si ça revient souvent, mettre un RPC gratuit avec clé dans `.env` (`SOLANA_RPC_URL`).
  - `live.bat` : écoute le canal 2 minutes et dit s'il est rapide, sans rien envoyer (peut tourner avec le bot).
- **Vérifié :** 247 tests du bot des calls (dont 52 nouveaux) ; le calcul des adresses de comptes de tokens
  sur la vraie blockchain (6 comptes sur 6 retrouvés, avec le bon token et le bon wallet) ; le RPC public
  répond en 30 ms ; la connexion réelle au canal depuis le bot et `run.py --live` de bout en bout.
- **PAS vérifié :** un call réel relayé par ce chemin (le canal était lent pendant tous les essais du bot) ;
  le nombre de fausses alertes en régime rapide ; la tenue sur plusieurs jours ; ce que fait pump.fun si
  beaucoup de bots écoutent ce canal. Le gain de 2 s est une estimation.
- **Aussi appris, utile ailleurs :** le site écrit lui-même qu'un call peut paraître dans le flux APRÈS un call
  créé plus tard (« created before the head but linked after it »). Le relevé, qui ne garde que les calls plus
  récents que le dernier vu, peut donc en manquer un, canal direct ou pas. Non corrigé ici, sauf pour les calls
  que le canal a annoncés.

---

## 2026-10-07 : second avis avant d'annoncer un palier (après une fausse alerte ×20)

- **Branche :** `zig/garde-fou-prix` (part de `zig/textes-anglais`). **Auteur :** zig, avec Claude. **Bot concerné :** `pumpfun-calls-bot`.
- **Ce qui s'est passé.** Le 4 octobre 2026 à 05:41 UTC (07:41 à l'horloge du PC, qui retarde de 2 h), le bot a annoncé dans le channel
  « ×20 atteint » sur le call Titcoin de slingoor (`2z1s9nrj…pump`, message du call n° 524), avec un multiple de **×1 724 297** : market cap
  affichée d'environ 1 690 milliards de dollars. C'était faux. Preuves :
  - Bougies GeckoTerminal du seul pool actif (Titcoin / WBTC, PumpSwap) : à cette minute le token valait 0,000826 $, soit **×0,84** le prix du
    call. Plus haut atteint dans les 72 h de suivi : **×1,39** (5 octobre, 02:00 UTC). Il n'a jamais touché x2.
  - Le relevé fautif vaut 1 697,58 $ pour un token à 0,0008 $. Aucun échange n'avait eu lieu dans le pool depuis 38 minutes.
  - Trois jours après, DexScreener, Jupiter et GeckoTerminal donnent tous 0,00104 $ (×1,06).
- **La cause.** Côté bot : `check_milestones` croyait **un seul relevé d'une seule source**, sans aucun contrôle, annonçait tout de suite et gardait
  le chiffre pour toujours (et comme ×20 est le dernier palier, le call sortait du suivi : le prix n'a jamais été relu). Côté source : **non
  identifiée**. Le journal ne gardait ni la source (DexScreener ou Jupiter) ni le prix reçu. Ce qu'on peut écarter : un mauvais pool choisi par
  notre code (DexScreener ne connaît qu'une paire pour ce token) et une erreur d'unité chez nous (le même code avait donné environ 520 relevés
  justes sur ce call avant celui-là). Ce pool est coté en WBTC, pas en SOL : une conversion ratée chez la source est plausible, pas prouvée.
- **Ce qui change.** Quand un relevé franchit un palier, le bot demande un second avis avant d'annoncer (`Bot.confirmed_multiple`) :
  1. Il redemande le prix aux **deux** sources en même temps (`Prices.quotes`, 80 à 200 ms mesurés). Si la plus haute dépasse la plus basse de
     plus de `confirm_ratio` (×2), le relevé est **ignoré** : pas d'alerte, rien de noté dans la base, et une ligne du journal donne les deux prix
     et leur source (une fois par 10 minutes et par call au plus). Le relevé suivant, 30 s après, repart de zéro. Pendant les 30 minutes
     qui suivent un désaccord (`DOUBT_S` dans `bot.py`), une source seule ne suffit plus pour ce call : sinon une source fausse pendant des
     heures finirait par être crue à la première panne passagère de l'autre.
  2. Si elles sont d'accord, l'alerte part comme avant, avec le prix de DexScreener relu à l'instant. Rien de plus strict qu'avant quand tout va bien.
  3. Si **une seule source** connaît le token (ou si l'autre ne répond pas), le prix est comparé au **relevé précédent**, 30 s avant : pas plus
     de ×2 d'écart, l'alerte part tout de suite ; sinon (ou s'il n'y a pas de relevé précédent : premier relevé du call, redémarrage du bot) on
     s'en tient au relevé précédent et c'est le relevé suivant qui tranche.
  Hors franchissement de palier, rien ne change et aucune requête n'est ajoutée (environ 170 paliers annoncés en 4,5 jours : c'est peu).
- **Mesures qui ont servi à régler le seuil (7 octobre 2026, 127 tokens suivis).** DexScreener en connaît 115, Jupiter 127. Quand les deux
  répondent : même prix à 0,06 % près en médiane, 9 sur 10 à moins de 2,7 % d'écart, 42 % au pire (un pool de 341 $ de liquidité). Les tokens
  connus de Jupiter seul sont surtout les tout nouveaux et ceux de « stonkfun ». D'où ×2 : très loin des écarts normaux, très en dessous d'un
  relevé absurde.
- **Réglage** (`pumpfun-calls-bot/config.toml`, section `[alerts]`) : `confirm_ratio = 2`. Plus petit (1.3) = plus strict, au prix de vrais
  paliers retardés de 30 s ou manqués quand le prix bouge vite. **`0` = aucun contrôle, comme avant.** Minimum accepté : 1,1.
- **Annuler :** `confirm_ratio = 0` puis relancer le bot ; ou « Revert » de la pull request. Rien à défaire en base (aucune colonne nouvelle).
- **Ce qu'il faut surveiller :**
  - Dans `data/bot.log`, les lignes `price of … not confirmed` : elles disent quelle source s'est trompée, et de combien. C'est ce qui manquait
    pour comprendre l'incident. Les lignes `seen by one price source only` sont normales (token connu d'une seule source).
  - Le nombre d'alertes x2 : s'il baisse nettement, le seuil est peut-être trop serré pour les tokens tout neufs.
- **Limites connues :**
  - Pour un token connu d'**une seule** source, le même prix faux donné à **deux relevés de suite** passe encore. Passent aussi : les deux
    sources fausses en même temps, et une source fausse pendant que l'autre est en panne plus de 30 minutes.
  - Un token connu d'une seule source qui fait vraiment plus de ×2 en 30 s est annoncé 30 s plus tard, ou pas du tout s'il est déjà retombé.
    Ça change un peu « x2 = le prix a touché x2 » pour ces cas-là seulement.
  - Un relevé faux qui ne franchit **pas** de palier (par exemple ×4,9 au lieu de ×2,1) est toujours noté dans `max_multiple` : l'erreur reste
    sous le palier suivant, elle ne déclenche rien. Idem pour un relevé faux vers le bas, qui peut fausser `low_multiple` (baisse avant le x2).
  - Le second avis prend jusqu'à 8 s si une source ne répond pas : les alertes suivantes du même relevé attendent.
- **Vérifié :** 19 tests ajoutés (`ConfirmTest` dans `tests/test_bot.py`, `tests/test_prices.py`, plus le réglage dans `tests/test_config.py`),
  dont l'incident rejoué avec ses vrais chiffres ; les deux suites passent (214 tests pour le bot des calls, 65 pour `abo-bot`). `Prices.quotes`
  essayé sur les vraies sources (lecture seule) pour 7 tokens. Un tour complet de `check_milestones` avec les vraies sources, sur une **copie** de
  la base et un envoi simulé : 145 calls relevés en 0,9 s, un palier rejoué confirmé par les deux sources. Sur une copie de la base, une fois la
  ligne Titcoin corrigée, `Store.best_call` (aperçus `image.bat` / `video.bat`) redonne le vrai meilleur call (Sí, ×25,8) au lieu de Titcoin.
- **Pas vérifié :** le vrai bot n'a pas tourné avec ce code (il tournait pendant le travail et n'a pas été relancé) : aucun message n'est parti
  sur Telegram avec ce contrôle, et aucun relevé faux réel n'a encore été refusé par lui (seulement dans les tests).
- **Reste à décider par zig (rien n'a été fait) :**
  1. **Le message faux est toujours dans le channel** : la réponse « ×20 atteint » au call Titcoin du 4 octobre (vers 09:41, heure de Paris),
     probablement avec l'image. À supprimer à la main dans Telegram, ou à corriger par un message.
  2. **La ligne de la base est toujours fausse** (`max_multiple` 1 724 297, `milestone` 20, heure de x2 remplie) : elle compte un x2, un x5, un x10
     et un x20 de trop dans les statistiques et sort comme « meilleur call » dans les aperçus. Correction proposée, à lancer avec l'accord de zig :
     `UPDATE calls SET max_multiple = 1.39, milestone = 0, x2_ts = NULL WHERE callout_id = '4ad45dee-1dc2-42cf-82c1-c52e78601787';`
     (1,39 = le vrai plus haut selon GeckoTerminal ; le call a plus de 72 h, il ne sera pas suivi de nouveau.)

## 2026-10-06 : audit des deux bots (bugs, sécurité, vitesse) et corrections

- **Branche :** `zig/textes-anglais` (même branche que le passage à l'anglais). **Auteur :** zig, avec Claude.
- **Méthode :** relecture du code des deux bots (flux, envoi, paiements, serveur de l'extension, base), corrections, un test par correction.
  Aucun secret trouvé dans Git (`git ls-files` : seulement les `.env.example`) ni dans l'historique.
- **Bugs corrigés :**
  1. *Bot des calls, un message refusé bloquait tout.* Si Telegram refusait UN message (texte invalide, trop long), le call restait en tête
     de file et était réessayé à chaque relevé : tous les calls suivants attendaient jusqu'à 30 minutes (âge maximum). Maintenant ce call est
     noté `refuse` dans la base, signalé dans le journal, et les suivants partent. Un mauvais token ou un channel introuvable ne comptent pas :
     là on réessaie, comme avant (`SendError.rejected`, `BAD_MESSAGE_WORDS` dans `telegram.py`).
  2. *abo-bot, la ronde pouvait sortir quelqu'un qui venait de payer.* La ronde (toutes les 60 s) lit la liste des présents, puis sort les
     expirés un par un en attendant Telegram à chaque fois. Un paiement crédité pendant ce temps était ignoré (fiche périmée) : la personne était
     sortie et recevait « accès terminé » juste après avoir payé. Chaque fiche est maintenant relue avant d'être jugée. Reproduit par un test avant la correction.
  3. *abo-bot, trop de transactions d'un coup sur le wallet.* Au-delà de 5 000 nouvelles transactions entre deux lectures (20 s), les plus anciennes
     n'étaient pas lues et le repère sautait par-dessus (un paiement manqué sans le moindre message). Quelqu'un pouvait le provoquer en envoyant
     du spam pour quelques centimes. Le bot prévient maintenant le propriétaire et le journal.
  4. *abo-bot, `/gift` avec `nan`, `inf` ou un nombre énorme* donnait une date impossible et faisait planter les messages suivants à cette personne.
     Le nombre de jours doit être entre 0 et 3 650. Un identifiant écrit avec des chiffres non ASCII ne plante plus la commande.
  5. *Extension : un nombre d'abonnés `NaN` ou infini* (JSON de Python l'accepte) faisait une erreur 500 ; il est maintenant ignoré.
- **Sécurité renforcée :**
  - Serveur local de l'extension (`127.0.0.1:8790`) : l'en-tête `Host` doit être `127.0.0.1`, `localhost` ou `::1`. Contre le « DNS rebinding »
    (une page web dont le nom pointerait vers l'ordinateur pour lire `/status`). Origine et boucle locale étaient déjà contrôlées.
  - Le lien « Attached image » d'un call n'est affiché que s'il commence par `https://` (un caller ne choisit pas un autre schéma de lien).
  - Logo des images de paliers : seulement en `https://`, et refusé au-delà de 16 millions de pixels (un petit fichier peut se décompresser
    en plusieurs gigaoctets de mémoire).
  - abo-bot : l'adresse du RPC (`[payment] rpc_url`) doit être en `https://` ; `http://` n'est accepté que vers `localhost`. Avant, le message
    d'erreur disait « https » mais `http://` passait, et ces adresses contiennent souvent une clé d'accès.
- **Vitesse :** rien d'anormal trouvé. Délai de détection (7,5 s) et fiches en parallèle inchangés ; les requêtes de la base sont petites
  (tables indexées, seuls les calls relayés sont gardés) ; les prix sont relevés par lots de 30.
- **Restes de français passés en anglais :** « Erreur inattendue », « injoignable », « en panne », « demande d'attendre », réponses d'erreur du serveur local.
- **Connu et laissé tel quel (choix, pas oubli) :**
  - Un call dont l'envoi échoue (panne de Telegram) n'est retenté que tant que le bot tourne : s'il s'arrête avant, il est perdu (la liste d'attente est en mémoire).
  - L'« expéditeur » d'un paiement est le payeur des frais : quelqu'un peut utiliser un autre wallet pour obtenir un deuxième essai avec dépôt. Décrit dans `CLAUDE.md`.
  - Tout programme de ce PC peut poster au serveur de l'extension (il n'a pas d'authentification) : c'est voulu, il n'écoute que sur la boucle locale.
  - Les alertes de paliers avec vidéo attendent la fabrication (5 à 7 s) les unes après les autres.
- **Annuler :** « Revert » de la pull request. Rien à défaire en base (`refuse` est un nouveau statut de la table `calls`, sans effet sur l'existant).
- **Vérifié :** 195 tests pour `pumpfun-calls-bot`, 65 pour `abo-bot`, dont un test par correction ci-dessus.
- **Pas vérifié :** aucun envoi réel (le refus d'un message par Telegram est simulé), et pas d'attaque DNS rebinding réelle (l'en-tête `Host` est testé).
- **À faire :** redémarrer les deux bots pour que les corrections soient actives.

## 2026-10-06 : les deux bots parlent anglais (messages, réponses, journaux, erreurs)

- **Branche :** `zig/textes-anglais`, posée sur `zig/baisse-avant-x2`. **Auteur :** zig, avec Claude.
- **État :** sur la branche, pas encore fusionné.
- **Ce qui change :** tout ce qui est *lu* passe en anglais, dans `pumpfun-calls-bot` et `abo-bot` : messages du channel (nouveau call, paliers, bilan
  de la sélection, ajouts/retraits de callers), messages privés d'`abo-bot` (bienvenue, essai, paiement, rappels, accès terminé, réponses des commandes
  d'administration), alertes au propriétaire, journaux, messages d'erreur de configuration, sorties de `run.py`, popup et description de l'extension Chrome,
  noms des formules dans `abo-bot/config.toml` (« 1 month », « 3 months »). Les dates s'écrivent `2026-10-06`, la durée `6 d 5 h`.
- **Ce qui ne change pas :** les commentaires du code, les explications de `config.toml`, les `.bat` et les documents (`CLAUDE.md`, ce fichier, `GUIDE-FUSION.md`,
  README) restent en français. La logique, les réglages et les chiffres ne bougent pas.
- **Commandes d'administration :** noms anglais (`/members`, `/gift`, `/remove`, `/status`, `/help` ; `/callers` et `/stats` inchangés). **Les anciens noms
  français marchent toujours** (`/abonnes`, `/offrir`, `/retirer`, `/etat`, `/aide`, et pour les abonnés `/payer`, `/abonnement`, `/prix`) : `COMMAND_ALIASES`
  dans `abobot/bot.py`. Un test le vérifie.
- **À savoir :** les anciennes lignes déjà en base (raison d'un caller retiré, nom d'une formule déjà commandée) restent en français ; seuls les nouveaux
  textes sont en anglais (voir plus bas pour la table `callers`). Si tu veux « 1 month » aussi pour les commandes en cours, il n'y a rien à faire : elles expirent d'elles-mêmes.
- **Branche de Valentin fusionnée dedans :** `valentin/dip-par-caller` (`/abonnes` en groupes essai / abonnés / expirés, baisse avant le x2 pour le caller
  **et** pour tous les callers, lignes vides entre les sections d'un call) est fusionnée dans cette branche le 6 octobre. Sa logique est gardée telle quelle,
  ses nouveaux textes sont passés en anglais (« On trial (1) », « Subscribed (1) », « Expired (3) »…). Fusionner `zig/textes-anglais` suffit donc pour avoir les deux.
- **Base du bot des calls :** les textes français déjà enregistrés (réussite de chaque caller, 109 lignes de la table `callers`) ont été convertis à la main
  sur le PC de zig, après une copie `data/callers.db.bak-avant-anglais`. Sur un autre PC, rien à faire : ils sont réécrits à la sélection suivante (6 h au plus).
- **Annuler :** « Revert » de la pull request. Rien à défaire en base.
- **Vérifié :** les deux suites de tests (189 pour `pumpfun-calls-bot`, 61 pour `abo-bot` après la fusion), avec les textes attendus passés en anglais. Un balayage du code
  ne trouve plus de texte français dans les chaînes affichées.
- **Pas vérifié :** aucun envoi réel sur Telegram ; la popup de l'extension n'a pas été rouverte dans Chrome (recharge l'extension pour voir le nouveau texte) ;
  les images et la vidéo des paliers étaient déjà en anglais et n'ont pas été touchées.

## 2026-10-05 : `pumpfun-calls-bot` : baisse habituelle avant le x2, affichée dans chaque call

- **Branche :** `zig/baisse-avant-x2`, posée sur `zig/discord-signaux` (elle-même sur `zig/video-paliers`). Pull request à ouvrir :
  https://github.com/OffNorth/pump-radar-bots/pull/new/zig/baisse-avant-x2
- **Auteur :** zig, avec Claude.
- **État :** sur la branche, pas encore fusionné. **Activé par défaut** (`[message] x2_dip = true`), comme le temps pour faire x2.
  Le bot de zig tourne avec depuis le 5 octobre à 19 h 21.

### Pourquoi
Quand le prix recule après un call, savoir de combien les calls de ce caller baissent d'habitude avant de faire x2 aide à décider quoi
faire : attendre, entrer plus bas, ou couper.

### Ce qui change
Sous la ligne du temps pour faire x2, une ligne de plus, sous l'une de ces deux formes :
- `📉 Avant leur x2, ses calls ne repassent en général pas sous le prix du call (6 sur 8 calls montés à x2)` quand plus de la moitié
  de ses calls montés à x2 ne sont jamais repassés sous le prix du call (à 1 % près, `X2_DIP_NOISE_PCT`) ;
- `📉 Avant leur x2, ses calls baissent en général de 12 % sous le prix du call (sur 8 calls montés à x2)` sinon.

Comment c'est mesuré :
- **Par le bot, sur les calls qu'il relaie.** Tant qu'un call n'a pas été relevé à x2, le bot garde le prix le plus bas qu'il a relevé,
  dans une nouvelle colonne `low_multiple` de la table `calls` (1 = le prix du call, 0,8 = 20 % dessous ; ajoutée toute seule aux bases
  existantes). Au premier relevé à x2 ou plus, ce plus bas est figé : une rechute après le x2 ne compte pas. La baisse d'un call est
  l'écart entre ce plus bas et le prix du call ; 0 % si le prix n'a jamais été relevé dessous.
- **Trop peu de recul sur un caller** (moins de 3 calls mesurés) : le chiffre est celui de tous les callers, et le texte le dit
  (`… (tous callers, 40 calls montés à x2)`). Moins de 3 au total : pas de ligne.
- **Les calls relayés avant cette modification ne comptent pas**, même s'ils font x2 plus tard : le bot n'a pas suivi leur début, leur
  plus bas serait faux. Leur `low_multiple` reste vide (« non mesuré »). Le compte de calls de cette ligne peut donc être plus petit
  que celui de la ligne du temps pour faire x2.

### Médiane, pas moyenne : ce que montre l'historique de zig
zig avait demandé la **moyenne** des baisses. Avant de l'afficher, elle a été mesurée le 5 octobre sur les calls déjà relayés et montés
à x2, avec les bougies d'une minute de GeckoTerminal (prix de fin de chaque minute, du call à la minute du x2). Sur les 88 calls montés
à x2, **73 ont pu être mesurés** (pour les 15 autres, GeckoTerminal n'a pas donné de bougies utilisables).

| | Calls | Jamais sous le prix du call | Baisse médiane | Baisse moyenne |
|---|---|---|---|---|
| Tous | 73 | 44 | 0 % | 13 % |
| x2 arrivé en moins d'une heure | 56 | 40 | 0 % | 8 % |
| dont x2 arrivé en moins de 10 minutes | 41 | 38 | 0 % | moins de 1 % |
| x2 arrivé après plus d'une heure | 17 | 4 | 22 % | 33 % |

- **Il y a deux sortes de x2.** Les rapides partent du prix du call et n'y repassent presque jamais (38 sur 41 quand le x2 arrive en
  moins de 10 minutes). Les lents sont presque tous repassés dessous avant (13 sur 17 quand le x2 arrive après plus d'une heure).
- **7 calls sur 73 ont chuté de 65 à 82 % avant leur x2.** Cinq d'entre eux n'ont fait x2 que 5 à 28 heures plus tard : le token est
  tombé, puis remonté bien après. Personne ne « tient » un call pour ce x2-là.
- **La moyenne (13 %) ne décrit aucun des deux** : presque aucun call ne baisse « de 13 % ». Afficher « baissent en moyenne de 13 % »
  aurait fait attendre un repli qui, le plus souvent, ne vient pas. C'est le même piège que pour le temps du x2 (98 min de moyenne, 8 min
  de médiane). (Le message du commit parle de 17 % : c'était la moyenne des 25 premiers calls mesurés.)
- La ligne donne donc la **médiane**, et quand elle vaut 0 elle dit combien de calls ne sont pas repassés sous le prix du call.
- **Les callers ne se ressemblent pas**, la ligne aura donc un sens par caller : cupsey, 6 calls sur 6 jamais sous le prix du call ;
  thedetective, 11 sur 13 ; ely, 6 sur 12, et les six autres ont baissé de 33 à 72 % avant leur x2 (médiane de ses 12 calls : 17 %).
- **Autre mesure faite au passage :** une minute après le call, le prix est déjà, au milieu, 30 % au-dessus du prix du call (le call
  fait monter le prix). Depuis ce prix-là, plus proche de celui d'un abonné, la baisse avant le x2 est de 14 % au milieu (23 % en
  moyenne). Voir le deuxième point ci-dessous.

### Ce qu'il faut savoir
- **Seuls les calls montés à x2 comptent.** Ceux qui n'ont jamais fait x2, souvent tombés bien plus bas, ne sont pas dans ce chiffre.
  La ligne ne dit donc **pas** qu'un call qui baisse autant remontera : elle dit de combien ont baissé ceux qui ont fini par faire x2.
- **C'est compté depuis le prix du call**, comme les paliers, pas depuis le prix auquel un abonné entre. Un abonné achète après le
  message, souvent plus haut : depuis son prix d'entrée, la baisse est plus forte que ce que dit la ligne (voir la mesure ci-dessus).
  Compter depuis le prix au moment du message serait plus parlant pour lui ; ce n'est pas fait (il faudrait garder ce prix).
- **Le prix est relevé toutes les `check_s` secondes (30)** : une chute éclair entre deux relevés n'est pas vue. La vraie baisse a pu
  être plus forte que le chiffre affiché, jamais plus faible. Sur l'historique, compter les mèches des bougies au lieu des prix de fin de
  minute fait passer de 44 à 41 calls « jamais sous le prix du call » (sur 73). Une baisse survenue pendant que le bot était arrêté
  n'est pas vue non plus.
- **Ça part de zéro** : l'historique n'a pas été recopié dans la base (les bougies d'une minute ne valent pas les relevés du bot). La
  ligne apparaît après 3 calls relayés depuis cette modification et montés à x2 (quelques heures chez zig), d'abord avec le chiffre de
  tous les callers.
- **Les autres lecteurs de `callers.db`** (`abo-bot/abobot/callsinfo.py`, Memebot) nomment leurs colonnes : la nouvelle colonne ne les gêne pas.

### Comment l'annuler
`x2_dip = false` dans `pumpfun-calls-bot/config.toml`, section `[message]`, puis relancer le bot. La colonne `low_multiple` peut rester.

### Fichiers modifiés
`callsbot/store.py` (`low_multiple`, `record`, `save_progress`, `x2_dips`), `callsbot/message.py` (`x2_dip_text`, `format_call`),
`callsbot/bot.py` (`publish`), `callsbot/config.py` et `config.toml` (`x2_dip`), tests (`test_store.py`, `test_message.py`, `test_bot.py`,
`test_config.py`), `README.md`, `CLAUDE.md`.

### Vérifié, et pas vérifié
- **Vérifié :** 6 tests nouveaux (plus bas gardé puis figé au x2, call jamais sous son prix compté pour 0, calls sans x2 ou non relayés
  écartés, ancienne base mise à jour sans compter ses anciens calls, les deux formes de la ligne, réglage). Les deux suites complètes
  passent (189 tests pour `pumpfun-calls-bot`, 59 pour `abo-bot`). Essai sur une copie de la vraie base de zig (198 calls) : colonne
  ajoutée, rien d'autre ne bouge. Le bot de zig a redémarré dessus sans erreur.
- **Pas vérifié :** la ligne dans un vrai message Telegram (elle apparaîtra après 3 x2 mesurés). Les chiffres de l'historique viennent
  de bougies d'une minute, pas des relevés du bot : ils donnent l'ordre de grandeur, pas ce que la ligne affichera exactement.

---

## 2026-10-05 : `pumpfun-calls-bot` : une partie des calls d'un caller recopiée dans un salon Discord (option)

- **Branche :** `zig/discord-signaux`, posée sur `zig/video-paliers` (pull request à ouvrir : https://github.com/OffNorth/pump-radar-bots/pull/new/zig/discord-signaux).
- **Auteur :** zig, avec Claude.
- **État :** sur la branche, pas encore fusionné. **Désactivé par défaut** (`[discord] enabled = false`) : sans y toucher, le bot se comporte comme avant.

### Pourquoi
Le serveur Discord « VIVE LES SOL » sert de vitrine au channel Telegram payant. Un salon de signaux gratuits y était prévu, mais vide :
il fallait y poster des calls à la main. Le bot peut le remplir seul avec une petite partie de ce qu'il relaie déjà.

### Ce qui change
Avec `[discord] enabled = true` et un webhook Discord dans `.env`, **un call sur `every` (3) de chaque caller de `callers` (`["ely"]`)**
est recopié dans le salon du webhook, juste après son envoi sur Telegram : le 1er, le 4e, le 7e… de ce caller.

- **Le message Discord ne nomme pas le caller** et ne reprend pas sa thèse : symbole et nom du token, adresse, market cap au call,
  liens de `[message] links`, puis la ligne libre `footer`. Peu de mots, pour les francophones comme les anglophones.
- **Il est affiché sous le nom `username`** (« Zig » dans `config.toml`) : c'est le nom du webhook, pas un message envoyé depuis le
  compte Discord de quelqu'un. Discord y ajoute l'étiquette « APP ».
- **Seuls les calls vraiment partis sur Telegram comptent.** Si le caller sort de la liste des bons callers, plus rien n'est recopié.
- **Le compte « 1 sur 3 » est gardé dans la mémoire du bot** (table `meta`, clé `discord_count:<identifiant du caller>`) : un
  redémarrage ne le remet pas à zéro.
- **Discord ne peut pas gêner Telegram** : la copie part après l'envoi Telegram, avec 4 secondes au plus. Si Discord refuse ou ne
  répond pas, c'est écrit dans le journal, le call n'est pas retenté là-bas, et le relais continue.
- Les alertes de paliers (x2, x5…) et la liste des callers **ne partent pas** sur Discord.

Fichiers : `callsbot/discord.py` (nouveau), `callsbot/config.py`, `callsbot/bot.py`, `run.py`, `config.toml`, `.env.example`, `tests/test_discord.py` (nouveau).

### Comment l'activer
1. Sur Discord : clic droit sur le salon (par exemple `free-signals`) > **Modifier le salon** > **Intégrations** > **Webhooks** >
   **Nouveau webhook** > **Copier l'URL du webhook**.
2. Dans `pumpfun-calls-bot/.env`, ajoute une ligne `DISCORD_WEBHOOK_URL=` suivie de l'adresse copiée. **C'est un secret** (qui a
   l'adresse peut écrire dans le salon) : jamais dans `config.toml`, jamais dans Git, jamais dans un message.
3. Dans `config.toml`, section `[discord]` : `enabled = true`. Règle `callers`, `every`, `username`, `avatar_url`, `footer` si besoin.
4. Relance le bot. La console dit « Discord : 1 call sur 3 de ely recopié sous le nom « Zig » ».

### Comment l'annuler
`enabled = false` dans `[discord]`, puis relance le bot. Pour couper tout de suite sans toucher au bot : supprime le webhook dans Discord.

### À surveiller
- **Le caller est reconnu par son nom pump.fun** (sans tenir compte des majuscules) ou par son wallet. Un nom peut changer : si plus rien
  n'arrive sur Discord alors que ses calls partent sur Telegram, mets son adresse de wallet dans `callers` à la place du nom.
- **Ces calls arrivent sur Discord sans retard**, en même temps que sur Telegram. Un tiers des calls d'ely est donc offert à tout le
  serveur : c'est voulu (vitrine), mais c'est à garder en tête pour la valeur de l'abonnement. Il n'y a pas de réglage de retard.
- **Le salon affiche les calls sous le nom de zig, pas sous celui du caller.** Le message ne dit pas qui a trouvé le token ; à chacun
  de juger si ça lui convient avant d'activer.
- Si « non recopié sur Discord : webhook refusé ou supprimé » apparaît dans la console, le webhook a été supprimé : refais l'étape 1.

### Ce qui a été vérifié, et ce qui ne l'a pas été
- **Vérifié :** 18 tests nouveaux (`tests/test_discord.py`) avec un faux salon Discord : un call sur trois, compte gardé après redémarrage,
  caller reconnu par nom ou wallet, autres callers ignorés, panne de Discord sans effet sur Telegram, call non parti sur Telegram ni
  recopié ni compté, erreurs qui ne montrent jamais l'adresse du webhook, réglages invalides refusés. Les deux suites complètes
  passent (183 tests pour `pumpfun-calls-bot`, 59 pour `abo-bot`). Aperçu du message fabriqué avec un vrai call d'ely de la mémoire du bot.
- **Pas vérifié :** aucun envoi réel à Discord. Le webhook n'existe pas encore, donc ni l'affichage dans le salon, ni le nom « Zig »,
  ni l'absence d'aperçus de liens n'ont été vus en vrai. À regarder au premier call recopié.

---

## 2026-10-05 : `pumpfun-calls-bot` : une vidéo à la place de l'image aux gros paliers (option)

- **Branche :** `zig/video-paliers` (pull request à ouvrir : https://github.com/OffNorth/pump-radar-bots/pull/new/zig/video-paliers).
- **Auteur :** zig, avec Claude.
- **État :** sur la branche, pas encore fusionné. **Désactivé par défaut** : sans toucher à `config.toml`, le bot envoie l'image comme avant.

### Pourquoi
L'alerte d'un gros palier (×5 et plus) part avec une image fixe. Une vidéo où l'on voit le prix monter depuis le call retient mieux l'œil dans
le channel, et montre le parcours réel du prix au lieu du seul résultat.

### Ce qui change
Avec `video = true` dans `[alerts]`, l'alerte part avec une **vidéo de 7 secondes** au lieu de l'image, à partir du même palier (`image_from`) :

1. 0,5 s : la carte habituelle, graphique arrêté au call, gain à +0 %.
2. 2,5 s : les bougies se tracent une à une jusqu'au palier ; la market cap, le multiple et le gain défilent.
3. 0,3 s : la flèche du gain arrive.
4. 3,5 s : l'image finale reste (c'est exactement l'image fixe d'avant), puis Telegram relance la vidéo.

Elle est envoyée comme « animation » Telegram (MP4 H.264 sans son, 1200 × 1200, 250 à 300 Ko) : lecture automatique, en boucle. Une vignette
(l'image finale en petit) évite que l'aperçu montre la carte encore vide.

**Le gain qui défile suit les vraies bougies de GeckoTerminal.** Si le prix est passé sous celui du call avant de monter, la vidéo le montre,
en rouge (« -22 % »). C'est voulu : une montée régulière inventée serait une fausse information (règle 5 de `CLAUDE.md`). Sans bougies
(GeckoTerminal muet), la vidéo trace la même courbe simple que l'image.

**L'image fixe n'a pas changé** : le dessin a été réorganisé (une `Scene` qui se dessine à un instant donné), et l'image obtenue a été comparée
à celle d'avant sur 6 cas (avec et sans bougies, logo, mascotte, noms longs, multiple énorme) : 0 pixel de différence.

### Comment l'activer
1. Installer ffmpeg dans l'environnement du bot (une fois, 30 Mo) : dans `pumpfun-calls-bot`,
   `venv\Scripts\python.exe -m pip install -r requirements.txt`. (`start.bat` ne le fait qu'à la toute première installation.)
2. Double-clic sur `video.bat` : fabrique un aperçu avec le call le mieux monté de la mémoire du bot et l'ouvre. Rien n'est envoyé.
3. Dans `config.toml`, section `[alerts]` : `video = true`, puis relancer le bot. Au lancement il écrit « Alertes des gros paliers en vidéo ».

### Comment l'annuler
`video = false` dans `config.toml`, puis relancer le bot. Rien d'autre à défaire.

### Ce qu'il faut savoir et surveiller
- **L'alerte part 5 à 7 secondes plus tard qu'avec l'image** (mesuré sur le PC de zig, bot en marche : 71 images à dessiner, 0,06 s chacune).
  L'image elle-même demandait déjà 5 à 10 s. Le relais des calls n'est pas ralenti (le dessin tourne à part), mais si plusieurs calls passent ×5
  dans le même relevé, leurs alertes partent l'une après l'autre.
- **Repli automatique** : ffmpeg absent, vidéo trop longue à faire (30 s) ou refusée par Telegram → l'alerte part avec l'image ; image impossible
  → en texte. Chercher « Vidéo » dans `data/bot.log` pour voir si cela arrive.
- **Sans ffmpeg, le bot ne s'arrête pas** : il écrit « ffmpeg n'est pas installé : alertes avec l'image, sans vidéo » et continue.
- La durée de chaque phase et la cadence (25 images par seconde) se règlent en tête de `callsbot/video.py`. Allonger le tracé retarde l'alerte d'autant.
- Le dessin se fait sur un seul fil d'exécution, exprès (voir `CLAUDE.md` §4).

### Ce qui a été vérifié, et ce qui ne l'a pas été
- **Vérifié :** les deux suites de tests (165 tests pour `pumpfun-calls-bot`, dont un vrai encodage par ffmpeg ; 59 pour `abo-bot`) ; l'image fixe
  identique au pixel près ; un aperçu réel fabriqué par `run.py --video` sur un call de la mémoire du bot (bougies réelles de GeckoTerminal), regardé
  image par image ; le fichier produit (H.264, 25 images/s, couleurs BT.709, index en tête pour une lecture immédiate).
- **PAS vérifié :** l'envoi réel à Telegram (`sendAnimation`) et son affichage dans le channel, sur téléphone comme sur ordinateur (lecture
  automatique, boucle, vignette) ; une alerte réelle en production ; le temps de fabrication sur le PC de Valentin. **Faire un essai réel avant
  de compter dessus.**

### Fichiers modifiés
`callsbot/video.py` (nouveau), `callsbot/card.py` (`Scene`, `Moment`, `trace`, `Card`, `CardMaker.build(video=…)`), `callsbot/telegram.py` (`send_video`,
fichiers joints), `callsbot/bot.py` (`send_alert`), `callsbot/config.py`, `config.toml`, `run.py` (`--video`), `video.bat` (nouveau), `requirements.txt`
(`imageio-ffmpeg`), `README.md`, tests (`test_video.py` nouveau, `test_card.py`, `test_bot.py`, `test_config.py`), `CLAUDE.md`.

---

## 2026-10-04 : `pumpfun-calls-bot` : les changements de la liste des callers ne vont plus qu'aux administrateurs

- **Branche :** directement sur `main`, à la demande du propriétaire du dépôt.
- **Auteur :** zig, avec Claude.
- **État :** dans `main`, actif (le bot de zig tourne avec).

### Pourquoi
Les messages « ➕ ajouté » / « ➖ retiré » et le bilan de la sélection partaient dans le channel. Ils intéressent ceux qui gèrent le channel,
pas les abonnés, et une sélection qui retire dix callers d'un coup noyait les calls.

### Ce qui change
`[selection] announce` n'est plus `true` / `false` mais un mode :

| Valeur | Qui reçoit les entrées et sorties de la liste |
|---|---|
| `"admins"` (nouveau défaut) | Les administrateurs du channel, chacun **en message privé** du bot. Rien dans le channel. |
| `"channel"` | Tout le channel (le comportement d'avant). `true` est lu comme `"channel"`. |
| `"off"` | Personne. `false` est lu comme `"off"`. |

Le bot des calls relit la liste des administrateurs du channel au plus toutes les 10 minutes (`getChatAdministrators`) et écrit à chacun, sauf aux bots.
Les calls et les alertes de paliers (x2, x5…) partent toujours dans le channel : seul ce qui concerne la liste des callers change.

### Ce qu'il faut savoir
- **Un administrateur doit avoir ouvert le bot une fois en privé** (`/start`), sinon Telegram interdit au bot de lui écrire : il est sauté, sans erreur.
  Si aucun administrateur n'est joignable, la console le dit (« Annonce non remise »).
- **C'est le bot des calls qui envoie ces messages privés**, pas `abo-bot`. Il ne lit toujours aucun message (pas de `getUpdates`) : les deux bots
  ne se gênent pas.
- Un nouvel administrateur reçoit les annonces au plus tard 10 minutes après sa nomination.

### Comment l'annuler
`announce = "channel"` dans `pumpfun-calls-bot/config.toml`, section `[selection]`, puis relancer le bot.

### Fichiers modifiés
`callsbot/config.py` (`_announce`), `callsbot/telegram.py` (`admins`, `send_admins`), `callsbot/bot.py` (`announce`), `config.toml`, `README.md`,
tests (`test_bot.py`, `test_config.py`), `CLAUDE.md`.

### Vérifié, et pas vérifié
- Vérifié : 136 tests verts pour ce bot ; sur le vrai channel, les deux administrateurs (zig et Valentin) sont joignables en privé par le bot
  (contrôle fait sans envoyer de message).
- **Pas vérifié :** une vraie annonce reçue en privé (elle arrivera au prochain changement de la liste).

---

## 2026-10-04 : `abo-bot` : `/callers` ne compte plus que les callers vraiment relayés (correction)

- **Branche :** `valentin/callers-seuil` — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/callers-seuil
- **Auteur :** Valentin, avec Claude.
- **État :** fusionné dans `main` le 2026-10-04 par zig (avec Claude), après essai sur la vraie base. Correction d'un défaut de la commande `/callers` ajoutée juste avant.

### Le problème
`/callers` affichait **22 callers suivis** alors que le bot des calls n'en relayait que **12** (seuil de 60 % de x2). Cause : `/callers` comptait le
drapeau « retenu » de la base, alors que le bot des calls applique en plus **le seuil actuel en direct** (`Bot.reload_good` : un seuil relevé dans `config.toml`
s'applique tout de suite). Dix callers avaient été retenus avec l'ancien seuil de 50 % et restent marqués « retenus » en base jusqu'à la prochaine sélection
(toutes les 6 h), qui les retirera officiellement et l'annoncera dans le channel. **Les notifications étaient donc correctes ; c'est l'affichage de `/callers` qui était faux.**

### Ce qui change
- `/callers` lit le seuil (`min_x2_pct`) et le rythme (`refresh_hours`) dans le `config.toml` du bot des calls (dossier au-dessus de la base) et applique la même règle que lui :
  **n'est compté « suivi » que le caller retenu ET au-dessus du seuil**. Illisible : les valeurs par défaut du code (60 % et 6 h).
- Les callers retenus mais sous le seuil sont signalés à part : « N autres avaient été retenus avec un ancien seuil : leurs calls ne sont plus relayés, ils seront retirés à
  la prochaine sélection (dans environ X) ».
- `/etat` compte aussi les callers de la même façon.
- Le rythme affiché (« toutes les 6 h ») suit maintenant le réglage réel.

### Ce que ça ne change pas
Aucun changement dans `pumpfun-calls-bot` : ce que le bot relaie n'est pas modifié. Seul l'affichage de `/callers` et `/etat` est corrigé.

### Ce qu'il faut savoir
- **Le nombre de bons callers sur le top 100 n'est pas encore connu.** La base ne contient que 53 callers jugés : ils datent de l'ancienne sélection (top 50). La sélection sur 100 callers,
  avec le seuil de 60 % **et** le contrôle des 30 jours, démarre à la prochaine échéance (6 h après la précédente) et prend 25 à 40 minutes. `/callers` affichera alors « sur 100 jugés ».
- **Annonces à prévoir dans le channel :** à cette sélection, chaque caller retenu à l'ancien seuil et qui ne remplit plus les critères est annoncé « ➖ retiré ». C'est normal.
- Le contrôle des 30 jours ne peut pas être revérifié depuis la base (le mois n'y est pas enregistré) : un caller reste donc compté jusqu'à son prochain jugement.

### Comment l'annuler
Revert de la pull request (voir `GUIDE-FUSION.md`). Aucun réglage, aucune donnée touchée.

### Fichiers modifiés
`abo-bot/abobot/callsinfo.py`, `abobot/bot.py`, `README.md`, `tests/test_commandes.py` (4 tests ajoutés), `CLAUDE.md`.

### Vérifié, et pas vérifié
Vérifié : les tests reproduisent exactement le cas observé (12 callers au-dessus de 60 %, 10 à 54 % retenus à l'ancien seuil, dernière sélection il y a 5 h 18 : « 12 callers suivis », « dans environ 42 min »).
Pas vérifié : sur le vrai bot, après le prochain cycle de sélection.

---

## 2026-10-04 : `pumpfun-calls-bot` : temps habituel pour faire x2, affiché dans chaque call

- **Branche :** directement sur `main`, à la demande du propriétaire du dépôt.
- **Auteur :** zig, avec Claude.
- **État :** dans `main`, actif (le bot de zig tourne déjà avec). Se coupe avec `[message] x2_time = false`.

### Pourquoi
En recevant un call, savoir si les x2 de ce caller arrivent d'habitude en 2 minutes ou en 6 heures change la façon de regarder le graphique.

### Ce qui change
Sous le nom du caller, une ligne de plus : `⏱ Ses x2 arrivent en général en 5 min (sur 7 calls montés à x2)`.
- **Mesure faite par le bot** sur les calls qu'il a relayés : de la publication du call au premier relevé de prix à x2 ou plus.
  L'heure est gardée dans une nouvelle colonne `x2_ts` de la table `calls` (ajoutée toute seule aux bases existantes).
- **Médiane, pas moyenne.** zig avait demandé le temps moyen ; mesuré sur ses 49 premiers calls montés à x2, la moyenne était de 98 min
  pour une médiane de 8 min, tirée vers le haut par quelques x2 arrivés après des heures. La moyenne aurait fait croire qu'il faut attendre
  1 h 30 alors que la moitié des x2 arrivent en moins de 10 minutes.
- **Trop peu de recul sur un caller** (moins de 3 calls montés à x2, `X2_TIME_MIN_CALLS`) : le chiffre affiché est celui de tous les callers,
  et le texte le dit (`Les x2 arrivent en général en 9 min (tous callers, 48 calls montés à x2)`). Moins de 3 au total : pas de ligne.

### Ce qu'il faut savoir
- **Seuls les calls montés à x2 comptent.** La ligne ne dit pas que le call fera x2 : elle dit combien de temps ça a pris quand c'est arrivé.
  Et « x2 » reste le prix qui a touché x2, pas un gain encaissable.
- **Précision : environ une minute** (prix relevés toutes les `check_s` secondes, DexScreener rafraîchi toutes les 30 s). Un x2 très bref entre deux relevés n'est pas vu.
- **Un x2 arrivé pendant que le bot était arrêté** est daté du premier relevé après le redémarrage, donc trop tard.
- **Historique de zig** : rempli une fois à partir des lignes « ×2 atteint » de son journal (48 calls ; 18 écartés parce que l'horloge du PC avait
  2 h de retard le 3 octobre). Une base neuve part de zéro et la ligne apparaît après 3 x2 mesurés.
- **Les autres lecteurs de `callers.db`** (`abo-bot/abobot/callsinfo.py`, Memebot) nomment leurs colonnes : la nouvelle colonne ne les gêne pas.

### Comment l'annuler
`x2_time = false` dans `pumpfun-calls-bot/config.toml`, section `[message]`, puis relancer le bot. La colonne `x2_ts` peut rester.

### Fichiers modifiés
`callsbot/store.py` (`x2_ts`, `save_progress`, `x2_delays`), `callsbot/message.py` (`x2_time_text`, `format_call`), `callsbot/bot.py` (`publish`),
`callsbot/config.py` et `config.toml` (`x2_time`), tests (`test_bot.py`, `test_message.py`, nouveau `test_store.py`), `CLAUDE.md`.

### Vérifié, et pas vérifié
- Vérifié : 133 tests verts pour ce bot, 55 pour `abo-bot` ; la base réelle de zig a reçu la colonne et le bot a redémarré dessus.
- **Pas vérifié :** la ligne dans un vrai message Telegram (elle apparaîtra au prochain call relayé).

---

## 2026-10-04 : `abo-bot` : commandes `/callers`, `/stats`, `/etat`, `/aide` pour les administrateurs

- **Branche :** `valentin/commandes-admin` (à partir de `main`) — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/commandes-admin
- **Auteur :** Valentin, avec Claude.
- **État :** fusionné dans `main` le 2026-10-04 par zig (avec Claude), après essai des trois commandes en lecture seule sur la vraie base.
  **Actif au relancement de `abo-bot`**, sans aucun réglage à changer.

### Pourquoi
Les administrateurs ne pouvaient interroger le bot que sur les abonnés (`/abonnes`, `/offrir`, `/retirer`). Pour savoir combien de callers
sont suivis, si le bot des calls tourne ou si ses calls montent à x2, il fallait ouvrir la console ou la base à la main.

### Ce que ça ajoute (en privé avec le bot, réservé aux administrateurs du channel)
| Commande | Réponse |
|---|---|
| `/callers` | **Nombre de callers suivis** sur le nombre jugé, les 15 meilleurs (x2 et calls), âge de la dernière sélection |
| `/stats` | Calls relayés (24 h, 7 jours), **taux de x2 observé**, abonnés (essai, abonnés, expirés), SOL encaissés |
| `/etat` | Le bot des calls est-il en marche ? (dernier call vu sur pump.fun, dernier call relayé, dernière sélection) |
| `/aide` | Rappelle la liste des commandes (c'est aussi ce que répond `/start` à un administrateur) |

### Comment ça marche
- **Les deux bots partagent le même bot Telegram**, et seul `abo-bot` lit les messages privés : c'est donc lui qui répond. Il lit la mémoire
  du bot des calls (`pumpfun-calls-bot/data/callers.db`) **en lecture seule** (ouverture SQLite `mode=ro` : impossible de l'abîmer ; un test vérifie que
  le fichier n'est pas modifié d'un octet). Aucun changement dans `pumpfun-calls-bot`.
- **Chemin de la base :** le dossier voisin par défaut. Réglable dans `abo-bot/config.toml`, section `[calls_bot]`, `db_path` (chemin relatif au dossier de `abo-bot`).
- **Base introuvable ou format changé :** réponse claire au lieu d'une erreur (« Je ne trouve pas la mémoire du bot des calls… »).
- **`/etat` :** « en marche » si le dernier call vu sur pump.fun date de moins de 5 minutes. Le fil de pump.fun reçoit des calls en continu : plus vieux = bot des
  calls arrêté ou bloqué (message d'alerte).

### Ce qu'il faut savoir
- **Le taux de x2 est honnête mais limité :** il ne compte que les calls relayés **il y a 3 à 7 jours** (le suivi de 72 h est terminé, sinon les plus récents le
  sous-estimeraient) et il n'apparaît qu'à partir de 10 calls. Il se base sur le palier annoncé, relevé toutes les 30 s depuis le prix du call : une pointe brève peut
  manquer, et **« x2 » veut dire que le prix a touché x2, pas qu'on pouvait encaisser x2** (rappel affiché sous le chiffre). Ce n'est donc pas une preuve de gain pour un abonné.
- **Dépendance entre les deux bots :** `callsinfo.py` lit les tables `callers`, `calls`, `meta` de `pumpfun-calls-bot/callsbot/store.py`. Si on change leur structure, le test
  `test_commandes.py` (qui reconstruit la base à partir du vrai `store.py`) le signale.
- **Les noms de callers sont échappés** avant d'être envoyés (un pseudo ne peut pas casser le message ni y glisser de HTML).
- **`/stats` n'est pas un rapport financier :** les SOL encaissés ne comptent que les paiements attribués à une commande.

### Comment l'annuler
Revert de la pull request (voir `GUIDE-FUSION.md`). Rien d'autre à défaire : aucun réglage obligatoire, aucune donnée modifiée.

### Fichiers modifiés
`abo-bot/abobot/callsinfo.py` (nouveau : lecture seule de la mémoire du bot des calls), `abobot/bot.py` (commandes, textes), `abobot/config.py` (`calls_db_path`),
`config.toml` (`[calls_bot]`), `README.md` (tableau des commandes), `tests/test_commandes.py` (19 tests), `CLAUDE.md` (section `abo-bot`).

### Vérifié, et pas vérifié
- Vérifié : 55 tests verts pour `abo-bot` (130 pour le bot des calls, inchangé) ; les tests utilisent une vraie base SQLite avec la structure réelle du bot des calls.
- **Pas vérifié :** les commandes sur ton bot réel avec ses vraies données (je n'ai pas sa base). Premier essai conseillé : taper `/callers`, `/stats` et `/etat` après
  quelques heures de fonctionnement et comparer avec `callers.bat`.

---

## 2026-10-04 : fusion des quatre branches de Valentin dans `main`, et `abo-bot` : dépôt d'essai déduit une seule fois

- **Branche :** directement sur `main`, à la demande du propriétaire du dépôt (fusions avec commit de fusion, puis le correctif).
- **Auteur :** zig, avec Claude.
- **État :** fusionné. Les entrées ci-dessous marquées « proposé, pas encore fusionné » sont donc maintenant **dans `main`**
  et actives au prochain lancement des bots (l'essai avec dépôt reste désactivé tant que `trial_deposit_sol = 0`).

### Le bug corrigé
Avec l'essai avec dépôt activé, le dépôt pouvait être déduit **deux fois** : la personne cliquait « 1 mois » puis « 3 mois »
avant de payer, recevait deux montants déjà réduits du dépôt, et payait les deux. Reproduit avant correction : 127 jours pour
3,9503 SOL au lieu de 4.

### Ce qui change
Quand un abonnement consomme le dépôt, les autres commandes non payées de ce membre passent à l'état `perime` (`VOID` dans
`abobot/store.py`) et ne sont plus reconnues. Si la personne paie quand même l'un de ces anciens montants, le paiement n'est
attribué à personne : le propriétaire est prévenu comme pour tout montant inconnu, et crédite à la main avec `/offrir`.
Le montant périmé n'est redonné à personne pendant 24 h. En redemandant la formule, la personne obtient le plein tarif.

### Ce qu'il faut savoir
- Sans dépôt (`trial_deposit_sol = 0`), rien ne change : aucune commande n'est jamais périmée.
- Cas rare : une commande plein tarif créée *avant* le dépôt d'essai est périmée elle aussi au premier abonnement. La payer
  ensuite déclenche l'alerte au propriétaire au lieu d'un crédit automatique.

### Fichiers modifiés
`abo-bot/abobot/store.py` (`VOID`, `record_payment`, `match_order`), `abo-bot/tests/test_depot.py` (un test de plus).

### Vérifié, et pas vérifié
- Vérifié : 36 tests verts pour `abo-bot`, 130 pour `pumpfun-calls-bot`, sur `main` après fusion.
- **Pas vérifié :** un vrai paiement et un vrai Telegram, comme pour le reste.

---

## 2026-10-04 : `pumpfun-calls-bot` : relais des calls plus rapide

- **Branche :** `valentin/vitesse-relais` (à partir de `valentin/selection-callers`, elle-même à partir de
  `valentin/essai-depot` : fusionner dans cet ordre) — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/vitesse-relais
- **Auteur :** Valentin, avec Claude.
- **État :** proposé, pas encore fusionné. **Actif dès la fusion**, avec repli automatique si pump.fun bloque.

### Pourquoi
Plus tôt la notification arrive, plus tôt on est sur le graphique. Avant de changer quoi que ce soit, j'ai mesuré d'où vient le
retard, sur 99 807 calls de pump.fun des dernières 24 h (relevés toutes les 7,5 s par un autre bot) :

| Étape | Mesure | Conclusion |
|---|---|---|
| Publication d'un call → vu par le bot | médiane **4,5 s**, 90 % des calls sous 7,6 s | c'est l'étape qui domine |
| Flux de pump.fun | non mis en cache (`cf-cache-status: DYNAMIC`), répond en 0,2 s | il est frais : seul le rythme de relevé compte |
| Fiche du token (Jupiter, DexScreener) | 30 à 150 ms | pas un frein en temps normal, mais pouvait bloquer 4 à 12 s si lent |
| Envoi Telegram | **pas mesuré** (je n'ai pas le token) | à vérifier chez toi : voir « Pas vérifié » |

Un call est vu en moyenne après **la moitié du délai entre deux relevés**, plus moins d'une seconde de publication. Le levier est
donc le rythme de relevé, limité par pump.fun (environ 10 requêtes par minute tolérées : mesuré à 5 s = bloqué, à 6 s = passe).

### Ce qui change
1. **Relevé toutes les 7,5 s au lieu de 10** (`interval_s`, nouveau minimum 7,5). Détection moyenne : environ 5,7 s → 4,5 s
   (gain d'environ 1,2 s par call, 2,5 s dans le pire cas). 8 requêtes par minute : marge de 20 % sous la limite.
2. **Repli automatique** : au premier blocage de pump.fun (HTTP 429), le bot passe seul à 10 s jusqu'au prochain démarrage et
   l'écrit dans la console (« Cadence ramenée »). Le blocage coûte le délai demandé par pump.fun (jusqu'à 10 minutes de calls
   perdus) **une seule fois**, pas en boucle.
3. **Le flux passe avant les statistiques pendant le jugement de la liste** (sélection des callers) : deux relevés du flux
   pour une requête de statistiques, au lieu d'un pour un. Sans cela, avec 100 callers à juger, le relevé tombait à 15 s pendant
   ~35 min toutes les 6 h. Maintenant ~11 s. Tant qu'aucun caller n'est retenu (premier lancement), rien n'est à relayer :
   la liste se bâtit à un pour un, comme avant.
4. **Fiches de token demandées en parallèle** pour tous les calls d'un même relevé, avec un plafond de 2 s
   (`lookup_timeout_s`) : un call ne reste plus bloqué derrière une fiche lente ou derrière les calls précédents, il part
   sans la fiche (nom, liquidité, détenteurs) si elle tarde. L'envoi garde l'ordre des calls.

### Pourquoi on ne peut pas aller plus vite
Descendre sous 7,5 s fait dépasser la limite de pump.fun : mesuré, à 5 s le blocage arrive en 80 secondes, et un blocage
fait perdre plus de calls que ce que le gain de rapidité en rapporterait. Pas touché aux alertes de paliers (x2, x5…) :
leur prix vient de DexScreener, rafraîchi toutes les 30 s par le site lui-même, donc relever plus vite ne servirait à rien.
Aller plus loin demanderait une autre source de calls (flux en temps réel, si pump.fun en offre un), à étudier à part.

### Comment l'ajuster ou l'annuler (`pumpfun-calls-bot/config.toml`, section `[polling]`)
| Pour… | Réglage |
|---|---|
| revenir à l'ancienne cadence | `interval_s = 10` |
| plus de sécurité contre les blocages | `interval_s = 10` (ou plus) |
| laisser plus de temps aux fiches de token | `lookup_timeout_s` (2 s) |

Annulation complète : Revert de la pull request.

### Fichiers modifiés
`callsbot/config.py` (minimum 7,5 s, nouveau réglage), `callsbot/bot.py` (priorité du flux, repli, fiches parallèles),
`config.toml`, `README.md` (cadence, vitesse), tests (`test_bot.py` nouvelle classe `SpeedTest`, `test_config.py`).

### Vérifié, et pas vérifié
- Vérifié : 130 tests verts pour ce bot (35 pour `abo-bot`), dont le repli après blocage, la priorité du flux, le plafond
  de la fiche et le parallélisme (trois fiches de 0,1 s en 0,1 s et non 0,3 s).
- **Pas vérifié :** le bot réel avec Telegram. Deux choses à regarder chez toi : (1) qu'aucun « Cadence ramenée » n'apparaît
  dans la console après quelques heures ; (2) le délai réel entre « Call posté il y a X s » et l'arrivée du message, qui dépend
  aussi de Telegram (non mesuré ici).

---

## 2026-10-04 : `pumpfun-calls-bot` : sélection des callers plus fiable

- **Branche :** `valentin/selection-callers` (à partir de `valentin/essai-depot` : fusionner d'abord celle-ci, ou fusionner
  les deux dans l'ordre) — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/selection-callers
- **Auteur :** Valentin, avec Claude.
- **État :** proposé, pas encore fusionné. **Actif dès la fusion** (contrairement à l'essai avec dépôt, il n'y a pas
  d'interrupteur général : les réglages de `config.toml` suffisent à revenir en arrière, voir plus bas).

### Pourquoi
Le classement pump.fun trie les callers par récompenses reçues, pas par fiabilité : en n'examinant que les 50 premiers, on
pouvait rater des callers réguliers moins médiatisés. Et un caller excellent une seule semaine (souvent par chance) était
retenu. On veut des callers qui marchent de façon régulière, avec au moins 60 % de calls à x2 sur 7 jours.

### Ce qui change
1. **Liste examinée plus large : 100 callers au lieu de 50** (`top`, 200 au plus).
2. **Seuil à 60 %** de calls à x2 sur 7 jours (le `config.toml` le disait déjà, mais le défaut du code et le README disaient 50 %).
3. **Régularité sur 30 jours :** en plus, le caller doit avoir au moins 10 calls et au moins 50 % à x2 sur 30 jours
   (`month_min_calls`, `month_min_x2_pct`). pump.fun renvoie 7 jours et 30 jours dans la même réponse : **aucune requête
   de plus par caller** (vérifié sur une vraie réponse de l'API : elle contient `daily`, `weekly`, `monthly`, `allTime`).
   Si les chiffres du mois manquent un jour, ce critère est ignoré : on ne retire personne sur un trou de données.
4. **Mise à jour automatique de la liste** : elle existait déjà (toutes les 6 h le classement est relu, tous sont rejugés,
   ajouts et retraits annoncés dans le channel). Ce n'est pas nouveau, mais c'est maintenant écrit dans le README et le
   `config.toml`, et couvert par un test de cycle complet (un caller sort, un autre entre, sans intervention).
5. **README à jour** (seuil 60 %, 100 callers, régularité, temps de construction de la liste). Le message d'annonce du bot
   mentionne aussi le critère des 30 jours.

### Ce qu'il faut savoir
- **Le relevé des calls est un peu plus lent pendant le jugement de la liste.** Les requêtes à pump.fun sont partagées entre
  le flux des calls et les statistiques des callers. Avec 100 callers, le jugement dure **25 à 40 minutes** (au lieu de 12 à
  20 pour 50), au lancement puis à chaque cycle de 6 h. L'entrée « relais plus rapide » (ci-dessus) fait passer le flux avant
  pendant ce temps (relevé toutes les ~11 s). Le nombre de requêtes par minute n'augmente pas, donc pas de risque de blocage
  supplémentaire. Si ce délai gêne : remettre `top = 50`.
- **Il y aura probablement moins de callers retenus** (critère plus strict) mais plus sûrs. Je n'ai pas mesuré combien :
  la liste réelle s'obtient avec `callers.bat` après le premier cycle.
- **Pas fait volontairement :** « x2 mesuré depuis le prix du call » reste tel quel (voulu : on relaie des calls de personnes
  qui marchent, on ne promet pas de x2) ; `min_calls` reste à 5 sur 7 jours (le contrôle des 30 jours le complète).

### Comment l'annuler ou l'ajuster (dans `pumpfun-calls-bot/config.toml`, section `[selection]`)
| Pour… | Réglage |
|---|---|
| retirer le contrôle des 30 jours | `check_month = false` |
| le rendre plus ou moins strict | `month_min_calls`, `month_min_x2_pct` |
| revenir à 50 callers examinés | `top = 50` |
| baisser le seuil de la semaine | `min_x2_pct` (60 aujourd'hui) |

Puis relancer le bot. Annulation complète : Revert de la pull request.

### Fichiers modifiés
`callsbot/config.py` (réglages), `callsbot/pumpfun.py` (une requête, plusieurs périodes), `callsbot/selection.py`
(verdict avec le mois), `callsbot/bot.py` (utilise la requête commune), `callsbot/message.py` (annonce), `config.toml`,
`README.md`, tests (`test_bot.py`, `test_config.py`, `test_message.py`, nouveau `test_pumpfun.py`).

### Vérifié, et pas vérifié
- Vérifié : 123 tests verts pour ce bot (35 pour `abo-bot`) ; le vrai `config.toml` se lit bien ; l'API renvoie bien les 30 jours.
- **Pas vérifié :** le comportement en vrai avec Telegram et 100 callers. Premier test conseillé : lancer le bot, regarder
  dans la console « Sélection : 100 callers du classement à juger », attendre la fin (~35 min) et lire le message de bilan.

---

## 2026-10-04 : `abo-bot` : essai avec dépôt (anti-abus)

- **Branche / pull request :** `valentin/essai-depot` — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/essai-depot
- **Auteur :** Valentin, avec Claude.
- **État :** proposé, pas encore fusionné. **Désactivé par défaut** : même fusionné, le bot se comporte comme avant tant que
  tu ne changes pas le réglage.

### Pourquoi
Aujourd'hui l'essai de 7 jours est gratuit et limité à un compte Telegram. Quelqu'un peut donc refaire un essai avec un
autre compte (numéro virtuel, deuxième SIM…). Un petit dépôt en SOL rend l'abus moins rentable, sans stocker de numéros de
téléphone (donc sans souci de données personnelles).

### Ce que ça fait
1. Avec le réglage activé, `/start` ne donne plus l'essai : le bot propose un bouton « Activer l'essai ».
2. La personne envoie le dépôt (par exemple 0,05 SOL). Le montant est **unique** (0,0501, 0,0502…), comme pour les
   abonnements : c'est lui qui dit de qui vient le paiement.
3. À la réception (environ une minute), l'essai de 7 jours démarre et la personne reçoit son lien d'entrée.
4. Le dépôt est **déduit de son premier abonnement** (le message de paiement le lui dit).
5. **Un wallet = un essai.** Si un wallet déjà utilisé paie le dépôt pour un autre compte Telegram, l'essai n'est pas
   activé : le bot te prévient en privé avec l'adresse du wallet et la transaction. À toi de rembourser, ou de faire
   `/offrir @pseudo 30` si c'est une erreur de sa part.

### Comment l'activer
Dans `abo-bot/config.toml`, section `[access]` :

```toml
trial_deposit_sol = 0.05   # 0 = essai gratuit comme avant (valeur par défaut)
```

Puis relancer le bot (`abo-bot/start.bat`). Conseil : lancer d'abord `abo-bot/verifier.bat`, qui contrôle le réglage.

### Comment l'annuler
Remettre `trial_deposit_sol = 0` et relancer le bot. Les essais déjà payés restent valables, et ceux qui ont versé un dépôt le voient
toujours déduit de leur premier abonnement (ils l'ont payé, c'est normal). Les nouveaux arrivants reçoivent de nouveau l'essai gratuit.

### Ce qu'il faut savoir avant d'activer
- **Les membres déjà dans le groupe sans essai sont sortis** (comme à la fin d'un essai), jusqu'à ce qu'ils versent le dépôt
  ou s'abonnent. Ceux qui ont déjà un essai ou un abonnement en cours ne sont pas touchés. Les administrateurs non plus.
- **Le dépôt reste acquis** si la personne ne s'abonne jamais ensuite. C'est voulu (c'est le prix de l'essai), mais à dire clairement
  aux gens, sinon ça fait « arnaque ». Le message du bot dit seulement qu'il est déduit du premier abonnement.
- **Le dépôt doit rester inférieur au prix de la formule la moins chère** : le bot refuse de démarrer sinon (message d'erreur clair).
- **Cela ne bloque pas un abuseur motivé** : il peut créer un nouveau wallet. Mais il doit alors le financer (frais + dépôt)
  pour chaque essai, ce qui rend l'abus moins rentable. À toi de juger si 0,05 SOL est le bon montant.
- **Le wallet compté est celui qui signe la transaction.** Un paiement depuis un exchange (adresse partagée par plusieurs clients)
  compte comme un seul wallet : deux personnes payant depuis le même exchange seraient vues comme le même wallet. Le
  bot recommande déjà de payer depuis un wallet personnel (Phantom, Solflare…).

### Ce qui a été modifié (fichiers)
| Fichier | Changement |
|---|---|
| `abo-bot/config.toml` | nouveau réglage `trial_deposit_sol` (commenté, à 0) |
| `abo-bot/abobot/config.py` | lecture et vérification du réglage |
| `abo-bot/abobot/store.py` | colonnes `credit_lamports` (membres) et `kind` (commandes) ; migration automatique des anciennes bases ; « un wallet = un essai » |
| `abo-bot/abobot/bot.py` | offre d'essai avec dépôt, commande de dépôt, crédit à la réception, déduction au premier abonnement |
| `abo-bot/README.md` | nouvelle section « Essai avec dépôt » |
| `abo-bot/tests/test_depot.py` | 14 nouveaux tests (35 au total, tous verts) |
| `abo-bot/tests/test_bot.py` | le faux RPC de test accepte un expéditeur (une ligne) |

### Ce qui a été vérifié, et ce qui ne l'a pas été
- Vérifié : les 35 tests passent ; le vrai `config.toml` se lit bien à 0 et à 0.05 ; une ancienne base se met à jour sans perdre les membres.
- **Pas vérifié :** un vrai paiement en SOL et un vrai bot Telegram. Premier test conseillé : activer le réglage avec un
  dépôt minuscule, faire l'essai avec un compte à toi, et regarder si le message de dépôt, l'essai, puis la déduction sur
  l'abonnement se passent bien. La logique de lecture des paiements n'a pas été touchée.

---

## 2026-10-04 : `CLAUDE.md` et `GUIDE-FUSION.md` : contexte partagé pour Claude, mode d'emploi des fusions

- **Branche / pull request :** `valentin/claude-md` — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/claude-md
- **Auteur :** Valentin, avec Claude.
- **État :** proposé, pas encore fusionné. Indépendante des autres PR.

### Pourquoi
Chacun de vous travaille avec son propre Claude, et les conversations ne se partagent pas. `CLAUDE.md` est lu automatiquement
par Claude Code à l'ouverture du dossier : il donne aux deux Claude la même description du projet et les mêmes règles.
`GUIDE-FUSION.md` explique comment fusionner les pull requests proposées sans connaître Git.

### Ce que ça change
- **`CLAUDE.md`** (racine) : le projet en une minute, vocabulaire, règles à ne jamais enfreindre (pas de secret dans Git, pas de trading,
  cadence minimale de pump.fun…), architecture détaillée des deux bots (fichiers, flux d'un call, sélection des callers, paiements par montant
  unique, essai avec dépôt), limites techniques **mesurées** (cadence de pump.fun, délai de détection), conventions de code, façon de répondre,
  façon de travailler à deux, choix volontaires à ne pas « corriger », idées non faites.
- **`GUIDE-FUSION.md`** (racine) : les quatre PR, leur ordre, comment fusionner sur GitHub (« Create a merge commit », jamais squash), tester avant,
  mettre à jour son PC, conflits, annulation, vérifications après fusion, et un texte à copier pour son Claude.
- **`.gitignore`** : deux lignes (`!/CLAUDE.md`, `!/GUIDE-FUSION.md`). Ton `.gitignore` ignore tout sauf une liste de fichiers : sans ces lignes,
  Git n'aurait pas suivi les nouveaux fichiers.
- **Aucun code des bots n'est touché.**
- **Règle ajoutée** : chaque modification s'explique dans `CHANGEMENTS.md`, dans le même commit.

### Comment l'annuler
Revert de la pull request (voir `GUIDE-FUSION.md`). Aucun effet sur les bots.

### Vérifié, et pas vérifié
Vérifié : la fusion des quatre branches dans `main` se fait sans conflit et les tests des deux bots passent après fusion (essai fait sur une copie).
Les chiffres de `CLAUDE.md` viennent des mesures décrites dans les entrées ci-dessus.
