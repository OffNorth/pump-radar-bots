# CLAUDE.md : tout ce qu'il faut savoir sur ce dépôt (pour Claude et pour les humains)

Ce fichier est lu automatiquement par Claude Code au démarrage d'une session dans ce dossier. Il est **partagé** :
Valentin et son associé travaillent chacun avec leur propre Claude, et les conversations ne se synchronisent pas.
Ce fichier, `CHANGEMENTS.md` et `GUIDE-FUSION.md` sont donc la mémoire commune. **Lis-les avant de modifier quoi que ce soit.**
Mets ce fichier à jour quand le projet change.

> **Statut des valeurs décrites ici.** Les réglages par défaut cités (100 callers examinés, relevé toutes les 7,5 s, contrôle
> des 30 jours, essai avec dépôt…) sont ceux obtenus **une fois les pull requests de `GUIDE-FUSION.md` fusionnées**. Tant
> qu'elles ne le sont pas, le code de `main` fait foi : vérifie `config.toml` et `git log` avant d'affirmer quoi que ce soit.

## 1. Le projet en une minute

Deux bots Telegram « Pump Radar » qui tournent ensemble sur le **même channel privé** :

| Dossier | Rôle |
|---|---|
| `pumpfun-calls-bot/` | Choisit les bons *callers* de pump.fun (classement public + statistiques de réussite), relaie leurs *calls* dans le channel quelques secondes après leur publication, et alerte quand un call atteint x2, x5, x10, x20. Contient aussi l'extension Chrome « Calls Scanner » (`extension/`) qui lit le fil de J7Tracker et relaie les messages de grandes personnalités. |
| `abo-bot/` | Portier du channel payant : essai (gratuit ou avec dépôt), abonnement payé en SOL, exclusion automatique de ceux dont l'accès est terminé, rappels 48 h et 24 h avant. |

**Public visé :** des gens qui veulent être prévenus vite d'un call de quelqu'un qui « marche », pour aller voir le graphique.
**On ne promet pas de x2** : ce sont des calls de personnes qui ont de bons résultats, pas un conseil d'achat.

**Aucun de ces bots ne trade, n'achète, ne vend, ne détient de clé privée.** `pumpfun-calls-bot` lit des données publiques et
écrit dans le channel. `abo-bot` lit la blockchain (RPC Solana) pour voir quels paiements arrivent sur un wallet
d'abonnement. Si une demande implique une clé privée, une seed phrase ou un envoi de SOL, **ne le fais pas** et dis-le.

## 2. Vocabulaire

| Mot | Sens |
|---|---|
| **call** (callout) | Un message public sur pump.fun où quelqu'un dit « ce token va monter », avec le prix et la market cap au moment du call. |
| **caller** | L'auteur d'un call. pump.fun publie un classement des callers les mieux récompensés (« callout rewards »). |
| **mint** | L'adresse d'un token Solana (identifiant unique du token). |
| **x2, x5…** | Le prix a atteint 2, 5… fois son prix au call. **« x2 » = le prix a TOUCHÉ x2 à un moment (plus haut atteint), pas qu'on pouvait encaisser x2.** |
| **bonding curve** | Phase de vie d'un token pump.fun avant sa migration vers un vrai pool. |
| **lamports** | Plus petite unité du SOL : 1 SOL = 1 000 000 000 lamports. Les montants sont comptés en lamports (entiers) dans le code pour éviter les erreurs d'arrondi. |
| **RPC** | Serveur qui répond aux questions sur la blockchain (adresse dans `abo-bot/config.toml`). |
| **BotFather** | Le bot Telegram qui crée les bots et donne leur token. |

## 3. Règles à ne jamais enfreindre

1. **Aucun secret dans Git.** `.env` (token Telegram, identifiant du channel, adresse du webhook Discord), `data/` (bases SQLite, journaux) et `venv/` sont
   ignorés. Ne jamais les committer, ni les afficher, ni les coller dans un message, un commit ou une issue. Si un token a fuité :
   le régénérer chez @BotFather. Le token fait partie de l'URL appelée : il ne doit **jamais** apparaître dans un journal ni dans
   un message d'erreur (le code décrit les erreurs par leur nature, jamais par l'URL).
2. **Le dépôt est privé** et ne contient que les deux bots (le `.gitignore` racine ignore tout le reste, sauf une liste
   blanche de fichiers). N'y ajoute pas d'autre projet. Un **nouveau fichier à la racine doit être ajouté à la liste blanche**
   du `.gitignore`, sinon Git l'ignore en silence.
3. **Pas de trading, pas de clé privée** (voir plus haut).
4. **Ne jamais réduire l'intervalle des requêtes à pump.fun sous 7,5 s** (voir §6). Un blocage fait perdre des calls.
5. **Ne jamais écrire de fausses informations dans les messages envoyés au channel** (chiffres inventés, promesses de gain).
6. **Ne rien publier sur `main` directement** : branche + pull request (voir §9).
7. **Ne modifie pas les clés `feed_head` et `clock_offset` de la table `meta` de `pumpfun-calls-bot/data/callers.db`** sans
   prévenir : le code indique qu'un autre programme (« Memebot ») les lit pour dater les calls avec la même horloge.

## 4. `pumpfun-calls-bot` : comment ça marche

### Fichiers
```
run.py              point d'entrée. Options : --test (envoie le call le plus récent), --callers (liste des bons callers),
                    --channels (identifiants des channels vus par le bot), --card (aperçu de l'image), --video (aperçu de la vidéo),
                    --console (affiche sans envoyer), --live (écoute le canal direct 2 minutes et dit s'il est rapide)
callsbot/bot.py     le cœur : boucles pump_loop (flux + sélection) et milestone_loop (paliers), publication des calls
callsbot/pumpfun.py client de l'API publique de pump.fun (flux des calls, classement, statistiques d'un caller)
callsbot/live.py    canal direct de pump.fun (option [live]) : le site y pousse la tête du flux, sans requête ; juge s'il est rapide
callsbot/holders.py quels callers suivis détiennent un token : adresse du compte de tokens calculée, une requête au RPC Solana (lecture seule)
callsbot/selection.py  judge() : la règle qui dit si un caller est « bon »
callsbot/odds.py    chances que CE call monte à x5 / x10 / x20 (régression logistique, étalonnée seule sur l'histoire du bot ; ligne 🎲 du message)
callsbot/store.py   mémoire SQLite (data/callers.db) : calls, callers, meta, signals, tweets
callsbot/tokens.py  fiche du token (Jupiter puis DexScreener) : nom, mcap, liquidité, détenteurs
callsbot/prices.py  prix actuels pour les paliers (DexScreener par lots de 30, Jupiter en secours) ; quotes() : le prix d'un token selon chaque source
callsbot/market.py + card.py  bougies GeckoTerminal et image envoyée aux gros paliers (Pillow)
callsbot/video.py   la même image en vidéo de 7 s (option [alerts] video) : déroulé et fabrication du MP4 avec ffmpeg
callsbot/inbox.py   petit serveur local (127.0.0.1:8790) qui reçoit ce que lit l'extension Chrome
callsbot/discord.py copie d'un call sur N de quelques callers vers un salon Discord, par un webhook (option [discord])
callsbot/agent.py   file des questions pour l'agent IA sur WhatsApp (option [agent]) ; sa réponse est publiée sous le call
whatsapp-agent/     extension Chrome (reprise de Paff4) qui pose ces questions dans WhatsApp Web et rend les réponses au bot
callsbot/message.py textes Telegram (HTML) ; telegram.py envoi ; config.py réglages ; log.py journal
extension/          extension Chrome (scanner.js, content.js, background.js, popup) — port 8790 fixe, réglée sur la structure de J7 du 3 octobre 2026
tests/              unittest (faux pump.fun, faux Telegram…) + extension/tests/scanner.test.js
```

### Le flux d'un call
1. `pump_loop` appelle `step()` à chaque requête : le **flux** (`/home-feed/new`, tous les calls de pump.fun) ou, parfois, les **statistiques**
   d'un caller. Toutes les requêtes à pump.fun passent par un seul point (`PumpFun._get`) qui impose un écart minimal (`interval_s`).
2. `poll_feed` garde les calls plus récents que `feed_head`, ne retient que ceux dont l'auteur est dans la liste des bons callers
   (ou dans `[[accounts]]`), jette ceux plus vieux que `max_age_min`, demande **en parallèle** la fiche de chaque token (plafonnée à
   `lookup_timeout_s` : passé ce délai le call part sans fiche), puis envoie **dans l'ordre** des calls.
   Avec `[polling] only_migrated` (**désactivé** depuis le 19 décembre 2026), seuls partent les calls dont la fiche dit le token **déjà migré** ; courbe ou stade inconnu :
   noté `non_migre`, jamais envoyé.
3. Chaque call envoyé est noté (jamais deux fois, même après redémarrage) et suivi pendant `track_hours` : `milestone_loop` relève les
   prix toutes les `check_s` s et envoie une alerte en réponse au message quand un palier est franchi (un palier sauté n'est pas rattrapé).
   **Un palier n'est annoncé qu'après un second avis** (`Bot.confirmed_multiple`, `[alerts] confirm_ratio`, 2 par défaut) : le prix est redemandé aux
   deux sources (`Prices.quotes` : DexScreener et Jupiter) et la plus haute ne doit pas dépasser la plus basse de plus de ×2 ; sinon le relevé est
   ignoré (ni alerte, ni note en base) et le journal donne les deux prix. Token connu d'une seule source : même limite par rapport au relevé précédent
   (30 s avant), sinon le relevé suivant tranche. Ne pas retirer ce contrôle : sans lui, un seul relevé faux part dans le channel (règle 5).
4. Le message d'un call porte, sous le nom du caller, le **temps habituel pour faire x2** (`x2_time_text` : médiane des calls relayés montés à x2,
   colonne `calls.x2_ts` ; celle de tous les callers tant que ce caller en a moins de 3). C'est une médiane **exprès** : la moyenne est tirée par quelques
   x2 tardifs (98 min contre 8 min mesurés). Ne pas la remplacer par la moyenne sans en parler.
5. Dessous, la **baisse habituelle avant le x2** (`x2_dip_text`, `[message] x2_dip`) : pour chaque call relayé monté à x2, le plus bas prix relevé
   entre le call et son premier relevé à x2 (colonne `calls.low_multiple`, 0,8 = 20 % sous le prix du call ; figée au x2), en % sous le prix
   du call ; médiane du caller, ou de tous tant qu'il a moins de 3 calls mesurés. Quand plus de la moitié ne sont pas repassés sous le prix du
   call, la ligne le dit et donne leur nombre. C'est une médiane **exprès**, là aussi : zig avait demandé la moyenne, mais elle mélange les x2
   rapides (presque jamais sous le prix du call) et les x2 arrivés des heures après une chute de 65 à 82 % (chiffres dans `CHANGEMENTS.md`).
   `low_multiple` vide = « non mesuré » (call relayé avant cette colonne) : ces calls ne comptent pas, exprès.
   **Ce chiffre ne porte que sur les calls qui ont fait x2** : il ne dit pas qu'un call qui baisse autant remontera. Ne pas le présenter autrement.
6. Dessous encore, la ligne **🎲 chances de x5 / x10 / x20 de CE call** (`odds.py`, `[message] odds`, **désactivée par défaut**, texte en anglais) : une régression logistique sur 5 critères connus à l'envoi (market cap au call,
   stade, % de x2 du caller sur 7 jours, détenteurs, liquidité ; un critère inconnu est neutre). Poids de départ appris sur les 331 premiers tokens du channel, puis **le bot s'étalonne
   seul** sur ses propres calls mûrs (`[odds] refit_hours`, modèle gardé dans `meta`, clé `odds_model`) : colonnes `calls.odds_feat / odds_p5 / odds_p10 / odds_p20`. x20 est déduit de x10 (7 cas
   seulement). **Ce n'est pas une promesse** (règle 5) : ne pas retirer « estimation … pas une promesse » ni le nombre de calls derrière le modèle. Une erreur dans ce calcul ne doit jamais bloquer
   un call. La capacité à départager les calls est modeste (AUC 0,63 pour x5) : ne pas la présenter comme une prédiction fiable.

### Canal direct de pump.fun (`[live]`, activé)
Le site pousse la tête du flux des calls (25 plus récents) sur un canal temps réel ; l'écouter ne coûte aucune requête.
Un message donne le token d'un call, **pas son auteur** : `holders.py` regarde sur la blockchain si un caller suivi détient
le token (`Bot.on_head`), et si oui le flux est relevé tout de suite (`wait_turn`, `turn_due`). Le canal ne publie rien :
il dit seulement QUAND relever ; c'est toujours `poll_feed` qui lit l'auteur et relaie.
- **Son rythme change et c'est pump.fun qui le règle** (mesuré le 10 octobre 2026 : un message toutes les 2 s, puis une heure
  après un toutes les 15 s, plus lent que le relevé). Le bot ne s'y fie que si `LiveFeed.fast()` est vrai ; sinon **il se
  comporte exactement comme sans canal**. Ne pas assouplir `QUIET_S` / `FRESH_S` sans mesure : un canal lent pris pour
  rapide ferait attendre les calls jusqu'à `idle_s`.
- **La règle 4 tient toujours** : l'écart minimal entre deux requêtes à pump.fun reste `interval_s`. Le gain vient de ce
  que le relevé ne tourne plus sans cesse quand le canal est rapide : la requête du call part alors sans attendre son tour.
  Ne jamais faire partir une requête « prioritaire » par-dessus cet écart.
- **Les identifiants du canal** (communs à tous les visiteurs du site) sont lus dans la page d'accueil de pump.fun au
  démarrage (`parse_access`) : jamais dans Git, `.env`, un journal ou une erreur (`Access` ne les affiche pas). Le bot ne se
  connecte qu'à un serveur en `.pump.fun`.
- **Une adresse de RPC avec clé est un secret** : `.env` (`SOLANA_RPC_URL`), jamais `config.toml` ; les erreurs ne la répètent pas.
- Accès non officiel : pump.fun annonce un passage à un accès par compte. Ce jour-là le bot continue avec le relevé.

### Image et vidéo des gros paliers (`[alerts] image_from`, `video`)
À partir de `image_from` (×5), l'alerte part avec une image du call (`card.py`). Avec `video = true` (**désactivé par défaut**), elle part avec une
vidéo MP4 de 7 s envoyée comme « animation » Telegram (lecture seule, en boucle, sans son) : le graphique se trace du call au palier pendant que le
gain défile, puis l'image finale reste. Une `Scene` (`card.py`) dessine l'image à un instant (`Moment`) ; `video.py` enchaîne les instants et les confie
à ffmpeg (paquet `imageio-ffmpeg`). Repli en chaîne : vidéo impossible ou refusée → image ; image impossible ou refusée → texte.
- **Le gain qui défile suit les vraies bougies** (`trace`), baisses comprises (en rouge sous le prix du call). Ne pas le remplacer par une montée
  régulière : ce serait une fausse information (règle 5).
- **L'image fixe ne doit pas changer** quand on touche à la vidéo : elle est le dernier instant de la scène. Vérifié au pixel près le 5 octobre 2026.
- Le dessin se fait sur **un seul fil d'exécution, exprès** : en parallèle on gagnerait 2 s, mais Pillow et FreeType n'y sont pas garantis sûrs,
  et un plantage arrêterait le bot.

### Copie vers Discord (`[discord]`, **désactivée par défaut**)
Vitrine du channel payant : un call sur `every` (3) de chaque caller de `callers` est recopié dans un salon du serveur Discord, par un
webhook, juste après son envoi sur Telegram (`Bot.copy_to_discord`, `discord.Mirror`). Le message **ne nomme pas le caller** et s'affiche
sous le nom `username`. Le compte « 1 sur N » est gardé dans `meta` (clés `discord_count:…`).
- **L'adresse du webhook est un secret** (`DISCORD_WEBHOOK_URL` dans `.env`) : même règle que le token Telegram, elle ne doit jamais
  apparaître dans un journal, une erreur, `config.toml` ou Git.
- **Discord ne doit jamais retarder ni bloquer Telegram** : la copie part après, avec 4 s au plus, et un échec n'est pas retenté.
- Rien d'autre ne part sur Discord (ni paliers, ni liste des callers). Aucun envoi réel n'a encore été essayé.

### Analyse des calls par un agent IA sur WhatsApp (`[agent]`, **désactivée par défaut**)
Chaque call relayé est mis en file **après** son envoi (`Bot.ask_agent`) ; l'extension `whatsapp-agent/` le prend sur la boîte de
réception (`/agent/next`), le pose à l'agent dans WhatsApp Web et rend sa réponse (`/agent/reply`) ; le bot la publie **en réponse au
call**, sous « AI take » avec la mention fixe « Automatic AI opinion, not financial advice. ».
- **L'agent ne doit jamais retarder le call** : la file ne fait aucun réseau, une erreur y est seulement journalisée.
- **Règle 5** : le bot ne vérifie pas le texte de l'agent. Ne pas retirer la mention, l'échappement HTML ni la coupe `max_chars`.
- **Le token Telegram reste dans le bot** : l'extension ne parle qu'à 127.0.0.1. Une réponse n'est publiée qu'une fois, et seulement
  pour une question posée par le bot (un redémarrage oublie les questions en cours).

### Sélection des bons callers (`[selection]`, toutes les `refresh_hours` h)
1. Lire le classement public (`/payouts/leaderboard`, 7 jours) : les `top` premiers (100 par défaut, 200 au plus). **Le classement est trié par
   récompenses reçues, pas par fiabilité** : plus la liste est large, plus on trouve de callers réguliers peu médiatisés.
2. Ceux qui ne sont plus au classement sont retirés. Les autres sont **rejugés un par un** sur `/users/{wallet}/callout-stats`. Cette
   unique requête renvoie `daily`, `weekly`, `monthly`, `allTime` : semaine **et** mois viennent de la même requête (aucun coût en plus).
3. Verdict (`judge`) : retenu si, sur la période jugée (7 jours), **au moins `min_calls` calls (5)** et **au moins `min_x2_pct` % à x2 (60)**,
   jugé sur le pourcentage **arrondi** (49,6 compte pour 50) ; **et**, si `check_month`, sur 30 jours **au moins 10 calls et 50 % à x2**
   (régularité : écarte les callers bons une seule semaine, souvent par chance). Statistiques absentes (panne de l'API) : on ne retire personne.
4. Les ajouts et retraits sont **annoncés aux administrateurs du channel, en message privé** (➕ / ➖), plus dans le channel (`[selection] announce` :
   `"admins"` par défaut, `"channel"`, `"off"`). Un résumé est envoyé la première fois seulement. Un administrateur qui n'a jamais fait `/start` au bot ne reçoit rien.
5. **La liste se met à jour toute seule**, sans intervention. Un caller retiré revient de lui-même s'il remplit de nouveau les critères.
6. **Scan manuel** : la commande `/scan` (administrateurs, en privé) relance la sélection tout de suite. C'est `abo-bot` qui la reçoit : il pose le fichier
   `pumpfun-calls-bot/data/scan.request` (`SCAN_REQUEST`), que le bot des calls prend à son tour suivant (`Bot.scan_requested`, `accept_scan`) : il le supprime,
   relit le classement et rejuge chaque caller **au rythme habituel** (aucune requête de plus par minute : la règle 4 tient), puis envoie un bilan de la liste.

### Priorité du flux
Pendant le jugement de la liste (25 à 40 min), le flux passe avant les statistiques : 2 relevés du flux pour 1 requête de statistiques
(`FEED_PER_STATS`) quand il y a des callers à relayer, 1 pour 1 sinon (premier lancement). Si le flux a du retard (plusieurs pages), il passe seul.

### Extension Chrome « Calls Scanner » et `inbox.py`
L'extension lit la page J7Tracker ouverte dans le navigateur de l'utilisateur (connecté par lui-même) et envoie au bot, sur `127.0.0.1:8790`,
les messages des comptes de `[extension] authors`. Le serveur n'accepte que la boucle locale et l'extension : **ne jamais l'ouvrir à
d'autres origines ni à une autre interface réseau**. L'extension ne clique sur rien et ne remplit rien. Elle est fragile : si J7 change sa page,
elle ne voit plus rien (la fenêtre de l'extension permet d'envoyer un aperçu de la page pour la régler de nouveau).

## 5. `abo-bot` : comment ça marche

### Fichiers
```
run.py                  point d'entrée. Options : --check (vérifie bot, groupe, droits, wallet sans rien changer). Trois tâches en parallèle :
                        poll_updates (messages Telegram, getUpdates), sweep toutes les 60 s (rappels + exclusions), check_payments toutes les check_s s
abobot/bot.py           toute la logique : accès, essai, commandes de paiement, crédit, commandes d'administration
abobot/store.py         mémoire SQLite (data/abonnes.db) : members, orders, payments, meta
abobot/solana.py        lecture des paiements reçus par le wallet via le RPC (aucune clé privée)
abobot/callsinfo.py      lecture SEULE de la mémoire du bot des calls (callers.db) pour /callers, /stats, /status : n'écrit jamais dedans
abobot/telegram.py, config.py, log.py
tests/                  unittest avec faux Telegram et faux RPC
```

### Principes
- **Un membre** a une date de fin d'accès (`until`). À l'échéance, le bot le sort du channel **sans le bannir** (il peut revenir en payant).
- **Paiement par montant unique** : chaque commande reçoit le prix **plus un multiple de 0,0001 SOL** (`AMOUNT_STEP`), jamais déjà donné
  récemment. C'est ce montant exact qui dit de quel membre vient le paiement. Un paiement d'un autre montant n'est attribué à personne :
  le propriétaire est prévenu avec l'adresse de l'expéditeur et crédite à la main (`/gift @username 30`).
- **Lecture des paiements** : on lit les transactions du wallet depuis un curseur (`cursor` dans `meta`) ; au tout premier lancement le curseur est
  posé sur la dernière transaction, donc l'historique du wallet ne règle aucune commande. « L'expéditeur » d'un paiement = le premier compte de la
  transaction (celui qui paie les frais).
- **Administrateurs du groupe** : jamais exclus, ne paient pas. Ils commandent le bot en privé : `/members`, `/gift`, `/remove`, et
  `/callers` (callers suivis), `/stats` (calls relayés, taux de x2, abonnés), `/status` (le bot des calls tourne-t-il ?), `/scan` (rescanner les callers maintenant), `/help`
  (les anciens noms français `/abonnes`, `/offrir`, `/retirer`, `/etat`, `/aide` marchent toujours : `COMMAND_ALIASES` dans `abobot/bot.py`). **C'est `abo-bot` qui répond**,
  car c'est le seul à lire les messages privés (les deux bots partagent le même bot Telegram). Pour `/callers`, `/stats` et `/status`, il lit
  `pumpfun-calls-bot/data/callers.db` **en lecture seule** (`[calls_bot] db_path`) et son `config.toml` (seuil `min_x2_pct`, `refresh_hours`) : un caller n'est compté
  comme suivi que s'il est retenu **et** au-dessus du seuil actuel, comme le fait `Bot.reload_good` du bot des calls (la base garde « retenu » jusqu'à la prochaine sélection). Ne jamais écrire dans cette base depuis `abo-bot` (`/scan` pose un fichier à part, `data/scan.request`, à côté de la base : c'est la seule chose qu'`abo-bot` écrit chez le bot des calls). Si la structure
  des tables `callers`, `calls`, `meta` change dans `pumpfun-calls-bot/callsbot/store.py`, adapte `abobot/callsinfo.py` (le test `test_commandes.py` le signale).
- **Le propriétaire du groupe est prévenu en privé** à chaque paiement ; il doit avoir ouvert le bot une fois (`/start`).
- Les paiements en **SOL uniquement** sont vus (pas les USDC).
- `.env` : si `abo-bot/.env` est vide, le bot reprend `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID` de `pumpfun-calls-bot/.env` (voir `SIBLING_ENV`
  dans `abobot/config.py`). **Deux programmes ne peuvent pas lire les messages du même bot en même temps** : lancer `channels.bat` du bot des calls pendant
  que `abo-bot` tourne provoque un conflit Telegram (le bot réessaie toutes les 15 s).
- `acquire_lock` empêche de lancer deux fois le même bot (sinon : messages en double).

### Essai avec dépôt (option, `[access] trial_deposit_sol`, 0 = désactivé par défaut)
Anti-abus : l'essai gratuit se contourne avec un autre compte Telegram (numéro virtuel, deuxième SIM). Avec `trial_deposit_sol > 0` :
1. `/start` ne donne plus l'essai ; le bot propose « Activer l'essai » et donne un **montant de dépôt unique**.
2. À la réception (environ une minute), l'essai démarre et la personne reçoit son lien d'entrée.
3. Le dépôt est **déduit du premier abonnement** (colonne `credit_lamports` des membres). On ne crédite que le dépôt demandé, pas le petit supplément du montant unique.
4. **Un wallet = un essai** (`Store.sender_has_trial`). Un dépôt d'un wallet déjà utilisé n'active rien : le paiement est noté, la personne et le propriétaire sont prévenus (à rembourser ou `/offrir`).
5. Les commandes ont une nature (`kind` : `plan` ou `essai`) ; les anciennes bases reçoivent les nouvelles colonnes automatiquement (`Store._migrate`).
6. Le dépôt reste acquis si la personne ne s'abonne jamais. Les membres déjà présents sans essai sont sortis à l'activation. Le dépôt doit être inférieur au prix de la formule la moins chère (le bot refuse de démarrer sinon).
Ne contourne pas ces règles sans en parler : elles ont été choisies exprès (voir `CHANGEMENTS.md`).

## 6. Limites techniques mesurées (à connaître avant de toucher à la vitesse)

- **pump.fun tolère environ 10 requêtes par minute** (Cloudflare, erreur 429 avec `Retry-After: 600`, soit 10 minutes de calls perdus). Mesuré le 2 octobre
  2026 : 15 s tient 30 min, 10 s tient 8 min, **5 s est bloqué en 80 s** (≈ 12 requêtes/min). Mesuré aussi sur un autre bot : 1 requête toutes les 6 s passe.
  Réglage par défaut **7,5 s = 8 requêtes/min**, minimum accepté 7,5 s. Au premier blocage, le bot **repasse seul à 10 s** jusqu'au redémarrage (`SAFE_INTERVAL_S`).
- **Délai de détection** mesuré (99 807 calls en 24 h, relevé à 7,5 s) : médiane **4,5 s** entre la publication d'un call et sa détection, 90 % sous 7,6 s.
  Le flux n'est pas mis en cache (`cf-cache-status: DYNAMIC`) : seul le rythme de relevé compte. Les fiches Jupiter / DexScreener répondent en 30 à 150 ms.
  Le délai d'envoi Telegram **n'a pas été mesuré**.
- **Canal direct** (mesuré le 10 octobre 2026) : en régime rapide, un call annoncé 1,1 s après sa publication (médiane sur
  36 calls, 90 % sous 1,75 s), un message toutes les 2 s. En régime lent, un message toutes les 15 s exactement : 7,6 s de
  médiane (118 calls), donc plus lent que le relevé. Silence complet observé pendant 8 minutes. Une requête au flux ou la
  page du site ne le réveillent pas. **La part du temps en régime rapide n'est pas connue** (le journal du bot la donne
  chaque heure). Le RPC public Solana répond en 30 ms à la requête groupée (11 wallets, 3 tokens).
- **Prix des paliers** : DexScreener se rafraîchit toutes les 30 s, donc relever plus vite (`check_s` < 30) ne sert à rien.
- **Les sources de prix peuvent donner un prix faux.** Le 4 octobre 2026, un seul relevé a donné 1 697 $ pour un token à 0,0008 $ (Titcoin, pool coté en
  WBTC) : alerte ×20 partie à tort, alors que les bougies GeckoTerminal montrent ×1,39 au plus haut en 72 h. La source fautive n'a pas pu être
  identifiée (le journal ne gardait ni la source ni le prix ; il les garde maintenant en cas de désaccord). Mesuré le 7 octobre 2026 sur les tokens
  suivis : DexScreener en connaît 9 sur 10, Jupiter tous ; quand les deux répondent, même prix à 0,06 % près en médiane, 90 % sous 2,7 % d'écart,
  42 % au pire (pool de 341 $) ; les deux répondent en 80 à 200 ms. Les tokens tout neufs ne sont souvent connus que de Jupiter.
- **GeckoTerminal** (images) bloque au-delà de ~6 requêtes en 10 s : les requêtes sont espacées (`PAUSE_S`).
- **Vidéo des gros paliers** (mesuré le 5 octobre 2026, PC de zig, bot en marche) : 5 à 7 s de fabrication en plus de l'image (71 images dessinées,
  0,06 s chacune), fichier de 250 à 300 Ko. Pendant ce temps le relais des calls continue (le dessin tourne à part), mais les alertes de paliers
  suivantes attendent. L'envoi et l'affichage dans Telegram **n'ont pas été essayés en vrai**.
- **Horloge du PC** : l'âge d'un call est compté à l'heure de pump.fun (en-tête `Date` de chaque réponse), pas à celle du PC, qui peut être décalée.
- Le flux ne contient que les calls dont l'auteur **détient le token** (un call sans position n'est pas vu). Solana uniquement.
- L'API de pump.fun est **non documentée** : son format peut changer sans prévenir (le code dit « le format a peut-être changé » dans ses erreurs).

## 7. Conventions de code

- **Commenter le code en français** : chaque constante, chaque champ de `config.toml` (rôle, unité, effet, limites), chaque règle non évidente
  (et le *pourquoi* : mesure, incident, décision). Le but est que chacun puisse modifier les réglages à la main sans aide.
- **Réglages dans `config.toml`**, pas de valeurs codées en dur ; chaque réglage est validé dans `config.py` avec un message d'erreur clair.
- **Montants en lamports (entiers)**, jamais en flottants, pour tout ce qui touche à l'argent.
- **Un test par changement de logique**, dans `tests/` (faux Telegram / faux pump.fun / faux RPC, jamais de vrai réseau dans les tests).
  Lancer **les deux** suites avant de committer :
  `cd pumpfun-calls-bot` puis `py -m unittest discover -s tests -t .` ; idem dans `abo-bot`. (Dans un `venv` : `venv\Scripts\python.exe -m unittest discover -s tests -t .`)
- Textes visibles par les abonnés et par toi (messages du channel et des messages privés, réponses des commandes, journaux, messages d'erreur, console, popup de l'extension) en **anglais** depuis le 6 octobre 2026.
  Les commentaires du code, `config.toml` et les documents du dépôt restent en **français**. Les images de calls sont aussi en anglais.
- Les `.bat` ne sont que des raccourcis : la logique est dans `run.py`.

## 8. Manières de répondre à l'utilisateur

- **Français simple, sans jargon inutile** : la personne n'est pas forcément développeuse. Explique ce que tu fais et pourquoi, avant de le faire.
- **Dis ce qui n'a PAS été vérifié.** Les tests utilisent des faux : aucun test ne remplace un essai réel avec un vrai Telegram et de vrais paiements.
- **Ne promets pas de gains** et n'écris pas de promesse de gain dans le code ou les messages du channel.
- **Avant une action qui sort de la machine** (push, publication, envoi de message Telegram, commande sur la blockchain), demande l'accord.

## 9. Travailler à deux sans se marcher dessus

1. `git pull` avant de commencer. Une **branche par sujet** (`prenom/sujet`), **pull request** relue par l'autre, jamais de push direct sur `main`.
2. `git add <fichiers précis>`, jamais `git add .` à l'aveugle (risque d'embarquer un secret).
3. Message de commit court, en français, qui dit le **pourquoi**.
4. **Chaque modification s'explique dans `CHANGEMENTS.md`**, dans le même commit : ce qui change, pourquoi, comment l'activer et l'annuler, ce qu'il faut
   surveiller, ce qui a été vérifié ou non. Entrée la plus récente en haut. Claude le fait **sans qu'on le lui demande**.
5. **Fusion de branches empilées : toujours « Create a merge commit »** (jamais « Squash and merge » ni « Rebase and merge »), sinon les branches suivantes
   entrent en conflit. Le mode d'emploi complet est dans `GUIDE-FUSION.md`.
6. Les conversations Claude ne se synchronisent pas : ce qui doit être partagé (décisions, pièges découverts, état d'avancement) s'écrit dans le dépôt.
7. Un problème en cours de fusion (conflit) : lis `GUIDE-FUSION.md`, section « Si GitHub dit qu'il y a des conflits ». Ne perds jamais les réglages personnels
   de l'autre (wallet, contact, liste de comptes…) en résolvant un conflit.

## 10. Journal des décisions et pièges (court ; le détail est dans `CHANGEMENTS.md`)

- **2026-10-02 / 03** : cadence de pump.fun mesurée (voir §6) ; extension J7 réglée sur la page du 3 octobre ; premier essai réel du bot des calls.
- **2026-10-04** : `CLAUDE.md`, `CHANGEMENTS.md` et `GUIDE-FUSION.md` créés. Quatre pull requests proposées : contexte partagé, essai avec dépôt (`abo-bot`),
  sélection des callers plus fiable (100 callers, seuil 60 %, régularité 30 jours), relais plus rapide (7,5 s, flux prioritaire, fiches parallèles). Raisons et
  réglages d'annulation dans `CHANGEMENTS.md`.
- **2026-10-05** : vidéo à la place de l'image aux gros paliers, en option (`[alerts] video`, désactivée par défaut), branche `zig/video-paliers`.
- **2026-10-05** : copie d'un call sur 3 du caller « ely » vers un salon Discord, sous le nom de zig, en option (`[discord]`, désactivée par défaut), branche `zig/discord-signaux`.
- **2026-10-05** : baisse habituelle avant le x2 dans chaque call (`[message] x2_dip`, activée par défaut, colonne `calls.low_multiple`), branche `zig/baisse-avant-x2`.
- **2026-10-12** : chances de x5 / x10 / x20 de chaque call, qui s'étalonnent seules (`[message] odds`), branche `valentin/score-chances`. Fusionnée le même jour dans `zig/fusion-octobre` avec le canal direct et le second avis des paliers : ligne traduite en anglais et **désactivée par défaut** (jamais vue dans le vrai channel, modèle peu discriminant). Éteinte, rien n'est enregistré ni étalonné.
- **2026-10-12** : scan manuel des callers par la commande `/scan` (branche `zig/scan-manuel`) : `abo-bot` pose un fichier de demande, le bot des calls le prend.
- **Choix volontaires (ne pas « corriger » sans en parler)** : « x2 » reste mesuré depuis le prix du call (on relaie des calls de personnes qui marchent, on
  ne promet pas de x2) ; `min_calls` reste à 5 sur 7 jours ; l'essai avec dépôt est désactivé par défaut ; les alertes de paliers ne sont pas accélérées (prix DexScreener
  toutes les 30 s) ; la vidéo des paliers est désactivée par défaut et montre le vrai parcours du prix, baisses comprises ;
  la baisse avant le x2 est une médiane (pas la moyenne), comptée depuis le prix du call, et les calls relayés avant sa mise en place n'y entrent pas.
- **2026-10-06** : tous les textes visibles des deux bots passent en anglais (branche `zig/textes-anglais`) ; commentaires, `config.toml` et docs restent en français. Les commandes d'administration ont des noms anglais, les anciens noms français restent acceptés.
- **2026-10-06** : audit des deux bots, voir `CHANGEMENTS.md`. À retenir : un message que Telegram refuse (`SendError.rejected`) est sauté, pas réessayé ; le serveur de l'extension vérifie aussi l'en-tête `Host` ; la ronde d'`abo-bot` relit chaque membre avant de le sortir.
- **2026-10-07** : second avis avant d'annoncer un palier (`[alerts] confirm_ratio`, activé par défaut), après une fausse alerte ×20 partie le 4 octobre
  sur un relevé de prix faux, branche `zig/garde-fou-prix`. Limite connue : une source seule qui donne le même prix faux à deux relevés de suite passe encore.
- **2026-10-10** : canal direct de pump.fun (`[live]`, branche `zig/flux-direct`), après la demande de zig d'un relevé toutes les 1 à 2 s
  (impossible en baissant l'intervalle). Le canal existe et a été mesuré à 1,1 s, mais **son rythme change** (15 s une heure plus tard) :
  le bot ne s'y fie que lorsqu'il est rapide. Aucun call réel n'est encore passé par ce chemin. À décider avec le journal : le garder ou non.
- **2026-12-17** : analyse de chaque call par un agent IA sur WhatsApp, publiée sous le call dans le channel (`[agent]`, désactivée
  par défaut), à partir de l'extension Paff4 de zig. Jamais essayée avec le vrai WhatsApp.
- **2026-12-17** : abo-bot demande au RPC les transactions Solana de version 1 (sinon la lecture des paiements bloquait dessus).
- **2026-12-17** : seuls les calls de tokens déjà migrés sont relayés (`[polling] only_migrated`, activé, demande de zig) ; retire ~4 calls sur 10,
  ceux qui touchent x2 le plus souvent (chiffres dans `CHANGEMENTS.md`).
- **2026-12-19** : `only_migrated` remis à `false` (demande de zig) : simulé sur 1 072 calls, les calls encore sur la courbe sont les plus rentables à copier.
- **Idées non faites** : regarder après quelques jours combien de temps le canal direct est rapide (ligne « Live channel: fast for » du journal) ;
  essayer la vidéo des paliers dans le vrai channel (lecture en boucle, vignette, téléphone) ; mesurer le délai Telegram réel ; mesurer sur données réelles si un abonné
  qui copie ces calls gagnerait de l'argent (prix d'entrée au moment du relais, frais réalistes) ; relever `min_calls` si trop de callers chanceux passent.
