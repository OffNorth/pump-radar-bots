# Bons callers pump.fun → Telegram

Un bot qui :

1. **cherche les meilleurs callers** dans le classement de pump.fun ;
2. **ne garde que ceux dont les calls font x2**, et retire ceux qui n'y arrivent plus ;
3. **relaie leurs calls** dans un channel Telegram, quelques secondes après leur publication ;
4. **prévient quand un call relayé atteint x2, x5, x10 et x20**.

Il ne fait que lire des données publiques et écrire dans ton channel : il n'achète rien,
n'a besoin d'aucun wallet ni d'aucun compte pump.fun.

> Un call relayé n'est pas un conseil. Lis « Ce que valent ces chiffres » plus bas avant
> de t'en servir pour trader.

## Mise en route

1. **Créer le bot Telegram.** Dans Telegram, ouvre **@BotFather**, envoie `/newbot`, suis
   les questions. Il te donne un token (`123456789:AA…`).
2. **L'ajouter au channel.** Dans ton channel ou ton groupe : Administrateurs → Ajouter un
   administrateur → ton bot, avec le droit de publier des messages.
3. **Remplir `.env`** (avec le Bloc-notes) :
   - `TELEGRAM_BOT_TOKEN=` le token de l'étape 1 ;
   - `TELEGRAM_CHAT_ID=` `@nom_du_channel` s'il est public. Sinon : publie un message
     dedans, lance **`channels.bat`**, et recopie l'identifiant affiché (il commence par `-100`).
4. **Double-clic sur `tester.bat`.** Un call de test et un exemple d'alerte doivent apparaître dans le channel.
   Sinon, la fenêtre dit quoi corriger.
5. **Double-clic sur `start.bat`.** Le bot tourne tant que la fenêtre reste ouverte.
   `Ctrl+C` ou fermer la fenêtre l'arrête.

Prérequis : Windows 10 ou 11, Python 3.11 ou plus récent.

Le token donne le contrôle du bot Telegram : il reste dans `.env`, sur cet ordinateur, et
n'est jamais écrit dans le journal.

## Comment les bons callers sont choisis

- **Point de départ : le classement pump.fun** des callers les mieux récompensés sur
  7 jours (les « callout rewards » que pump.fun verse aux auteurs de calls). Ce classement
  est trié par récompenses reçues, pas par fiabilité : le bot en examine donc **les 100
  premiers** (réglable, 200 au plus) pour ne pas rater un caller régulier peu médiatisé.
- **Critère : ses calls font x2.** Pour chacun, le bot lit les statistiques que pump.fun
  publie sur son profil. Il est retenu si, sur les 7 derniers jours, il a publié au moins
  5 calls et qu'**au moins 60 %** d'entre eux sont montés à x2.
- **Régularité.** Il doit aussi tenir sur 30 jours : au moins 10 calls et au moins 50 % à x2.
  Un caller excellent une seule semaine, souvent par chance, est écarté. Ces chiffres
  viennent de la même requête à pump.fun : aucune requête de plus par caller.
- **La liste se met à jour toute seule**, sans rien faire. Toutes les 6 heures, le classement
  est relu et chacun est rejugé : les nouveaux qui remplissent les critères sont **ajoutés**,
  ceux qui ne les remplissent plus ou qui sortent du classement sont **retirés** (leurs calls
  ne sont plus relayés). Un caller retiré revient de lui-même s'il remplit de nouveau les
  critères. Un message dans le channel annonce chaque entrée et chaque sortie.
- **Le channel est prévenu** : un message résume la liste la première fois, puis un
  message à chaque entrée (➕) ou sortie (➖).

Mesuré le 2 octobre 2026 sur les 43 premiers du classement, avec l'ancien seuil de 50 %
sur 7 jours seulement : 15 remplissaient le critère (de 50 % à 100 % de calls à x2), 28 non
(de 21 % à 49 %). Ensemble, ces 15 callers publient une centaine de calls par jour. Avec le
seuil actuel (60 % sur 7 jours, plus 50 % sur 30 jours) et une liste plus large, ces chiffres
changent : la liste réelle est donnée par `callers.bat`.

`callers.bat` affiche la liste actuelle.

## Ce que reçoit le channel

Un nouveau call :

```
🔔 Nouveau call de cupsey
📈 x2 sur 82 % de ses 22 calls sur 7 jours
⏱ Ses x2 arrivent en général en 6 min (sur 8 calls montés à x2)
📉 Avant leur x2, ses calls ne repassent en général pas sous le prix du call (6 sur 8 calls montés à x2)

$Moose · Justice For The Troy Moose
6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh

💬 New viral animal story with news articles and Twitter trending. Pnut narrative

🎯 Mcap au call : $81.2K
📊 Mcap actuelle : $84.0K (×1.03)
💧 Liquidité $12.7K · 1 362 détenteurs · Âge 16 min · Migré
🕒 Call posté il y a 12 s

Terminal · pump.fun · Axiom · GMGN · DexScreener
```

Un palier atteint, envoyé en réponse au message du call :

```
🚀 ×5 atteint · $Moose
Call de cupsey, il y a 2 h 14
🎯 Mcap au call $81.2K → 📊 $412.5K (×5.08)
6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh
```

À partir de ×5 (réglage `image_from`), ce message part en légende d'une **image du
call** : logo du token, « CALLED AT 45.6K MC », graphique en bougies depuis le call avec
le niveau du call et le niveau atteint, gain en pour cent, fiche du call (adresse, caller,
temps écoulé). Double-clic sur `image.bat` pour en voir un aperçu, fait avec le call le
mieux monté de la mémoire du bot ; rien n'est envoyé.

- Le graphique et le logo viennent de GeckoTerminal. S'il ne répond pas, l'image part
  avec une simple courbe ou l'initiale du token ; si l'image ne peut pas être faite en
  25 secondes ou si Telegram la refuse, l'alerte part en texte comme avant.
- L'image retarde l'alerte de 5 à 10 secondes (lecture du marché, puis dessin).
- Le texte de l'image est en anglais, comme les visuels de calls dont elle reprend le style.
- Pour y mettre une mascotte, dépose `assets/mascotte.png` (fond transparent) : elle
  occupe le coin en bas à droite à la place du logo.

**En vidéo plutôt qu'en image** (`video = true` dans `[alerts]`, désactivé par défaut) :
la même image, animée pendant 7 secondes. Le graphique part du call, les bougies se tracent
jusqu'au palier pendant que la market cap et le gain défilent, puis l'image finale reste.
Telegram la lit seul et en boucle, sans son. Double-clic sur `video.bat` pour un aperçu ;
rien n'est envoyé.

- Le gain qui défile suit les vraies bougies : si le prix est passé sous celui du call
  avant de monter, la vidéo le montre (en rouge), elle n'invente pas une montée régulière.
- Elle demande le paquet `imageio-ffmpeg` (30 Mo), qui apporte ffmpeg. Sur une installation
  d'avant le 5 octobre 2026 : `venv\Scripts\python.exe -m pip install -r requirements.txt`.
  Sans lui, le bot le dit au lancement et garde l'image.
- Elle retarde l'alerte de 5 à 7 secondes de plus que l'image (le temps de la dessiner).
  Si elle échoue ou si Telegram la refuse, l'alerte part avec l'image ; sans image, en texte.
- Sa durée et sa cadence se règlent en tête de `callsbot/video.py`.

Un changement dans la liste :

```
➖ slingoor retiré des bons callers
x2 sur 41 % de ses 212 calls sur 7 jours (minimum 60 %)
```

## Extension Chrome : les messages des grandes personnalités sur J7Tracker

Le dossier `extension` contient une extension Chrome, **Calls Scanner**. Elle lit le fil
de J7Tracker dans ton navigateur, là où tu t'es connecté toi-même, et transmet au bot les
messages des comptes de ta liste (Elon Musk, Donald Trump, CZ, Vitalik…). Le bot les relaie
dans le channel :

```
🗣 Elon Musk (@elonmusk) a posté
👥 221M abonnés

💬 Kekius Maximus

🔗 Voir le message
```

Si le message cite l'adresse d'un token, sa fiche est jointe (nom, capitalisation,
liquidité, liens Terminal, pump.fun, Axiom…).

**Installation**

1. Lance le bot (`start.bat`) : c'est lui qui reçoit ce que l'extension envoie.
2. Dans Chrome, ouvre `chrome://extensions`, active **Mode développeur** (en haut à
   droite), clique **Charger l'extension non empaquetée** et choisis le dossier
   `extension` du bot (pas le dossier d'une page enregistrée).
3. Ouvre J7Tracker, connecte-toi, affiche le fil des messages. Si l'onglet était déjà
   ouvert, recharge-le.
4. Clique sur l'icône de l'extension : elle doit afficher « Bot sur ce PC : en marche »
   et le nombre de comptes suivis.

Après une mise à jour des fichiers de l'extension : `chrome://extensions`, flèche
**Actualiser** sur la carte de l'extension, puis recharger l'onglet J7Tracker.

**Les comptes suivis** sont dans `config.toml`, section `[extension]`, liste `authors` :
26 grandes personnalités par défaut, à compléter ou réduire à volonté (noms de compte X).
Un compte n'apparaît que si J7Tracker le suit lui-même.

**Ce qu'il faut savoir**

- **L'onglet J7 doit rester ouvert**, et le bot lancé. Onglet fermé, session J7 expirée
  ou PC éteint : plus rien n'arrive.
- **Réponses et repartages.** Les réponses de ces comptes sont relayées (`replies`), pas
  leurs repartages sans commentaire (`retweets`). Elon Musk écrit des dizaines de réponses
  par jour : passe `replies` à `false` si c'est trop.
- **Jamais deux fois le même message**, même après un redémarrage, et rien de plus vieux
  que 10 minutes : une page rechargée réaffiche d'anciens messages, qui ne repartent pas.
- **30 messages par heure au plus** (`max_per_hour`).
- **Rien ne sort de ton PC** à part le message Telegram : l'extension ne parle qu'au bot,
  sur `127.0.0.1`, et ne lit que les pages J7Tracker. Elle ne clique sur rien et ne
  remplit rien.
- **Ton compte J7 est en jeu** si J7 interdit ce genre de lecture : leurs conditions
  d'utilisation n'ont pas été trouvées.
- **L'extension est réglée sur la structure de J7 du 3 octobre 2026.** Si J7 change sa
  page et que plus rien n'arrive, clique **Envoyer un aperçu de la page au bot** dans la
  fenêtre de l'extension : la structure de la page est enregistrée dans
  `data\extension-apercu.html`, ce qui permet de la régler de nouveau.

La fenêtre de l'extension montre aussi les derniers envois et ce que le bot en a fait
(relayé, ou ignoré avec la raison), et permet de couper la lecture.

**Autre usage, désactivé par défaut** (`relay_tokens = true`) : relayer tout token dont
l'adresse est citée dans un message du fil, quel qu'en soit l'auteur. Essayé en direct le
3 octobre : 9 tokens relayés en 5 minutes, tous cités par de petits comptes inconnus.

## Ce que valent ces chiffres

- **« x2 » veut dire : le prix a touché x2 à un moment après le call**, pas qu'on pouvait
  encaisser x2. C'est la mesure de pump.fun (le plus haut atteint). Un caller très suivi
  fait monter le prix par son call lui-même, dans les secondes qui suivent : ceux qui
  achètent après le message arrivent plus haut que le prix du call. Exemple relevé le
  2 octobre : cupsey, 82 % de calls à x2 sur 7 jours, et pourtant 9 de ses 10 derniers
  calls cotaient entre ×0,07 et ×0,98 de leur prix d'appel quelques heures à deux jours
  plus tard.
- **Les paliers sont comptés depuis le prix du call**, pas depuis le prix au moment où le
  message est arrivé dans le channel.
- **« Avant leur x2, ses calls ne repassent en général pas sous le prix du call (6 sur 8) »**,
  ou **« … baissent en général de 12 % sous le prix du call »** : pour chaque call relayé qui a
  fini par faire x2, le bot garde le prix le plus bas qu'il a relevé entre le call et ce x2, et
  le compare au prix du call. La ligne donne la baisse du call « du milieu » (la moitié baissent
  moins, l'autre moitié plus) ; quand plus de la moitié ne sont jamais repassés sous le prix du
  call, elle le dit et donne leur nombre. Trois limites : seuls les calls montés à x2 comptent
  (ceux qui n'ont jamais fait x2, souvent tombés bien plus bas, n'y sont pas : ce chiffre ne dit
  pas qu'un call qui baisse autant remontera) ; le prix est relevé toutes les 30 secondes, donc
  une chute éclair entre deux relevés n'est pas vue et la vraie baisse a pu être plus forte ; et,
  comme les paliers, c'est compté depuis le prix du call, pas depuis le prix auquel tu serais
  entré, souvent plus haut.
- **Le prix est relevé toutes les 30 secondes** : une pointe plus brève peut ne pas
  déclencher d'alerte, et l'alerte arrive jusqu'à une minute après le palier. Lors d'un
  essai, pump.fun affichait un plus haut de ×1,98 sur un call dont le bot n'avait vu que
  ×1,63.
- **Un palier sauté n'est pas rattrapé** : un call qui passe d'un coup de ×1 à ×6 donne
  l'alerte ×5, pas l'alerte ×2.
- **Un palier n'est annoncé qu'après un second avis** (`[alerts] confirm_ratio`) : le prix est
  redemandé à DexScreener et à Jupiter, et l'alerte ne part que si les deux sont d'accord (au
  plus du simple au double). Si une seule source connaît le token, le prix est comparé au relevé
  précédent : un bond de plus de ×2 en 30 secondes attend le relevé suivant. Le 4 octobre 2026,
  sans ce contrôle, un seul relevé faux avait fait partir une alerte ×20 sur un token resté
  sous ×1,4. Ce que ça n'empêche pas : une source seule qui donnerait le même prix faux à deux
  relevés de suite, ou les deux sources fausses en même temps.

## Comment il se comporte

- **Au premier lancement**, la liste se construit : compter environ 25 minutes pour juger les
  100 callers (rien n'est encore à relayer, un tour sur deux sert aux statistiques). Les calls d'un
  caller sont relayés dès qu'il est retenu. Ensuite, à chaque cycle de 6 heures, le jugement prend
  environ 40 minutes, mais le flux des calls passe avant (deux relevés pour une requête de
  statistiques). Les calls déjà publiés avant le lancement ne sont pas envoyés.
- **Jamais deux fois le même call ni la même alerte**, même après un redémarrage (mémoire
  dans `data/callers.db`).
- **Si Telegram refuse ou ne répond pas**, le call est retenté au relevé suivant.
- **Si le bot est arrêté**, les calls publiés pendant l'arrêt sont perdus : il reprend au
  présent. Les calls déjà relayés, eux, restent suivis pour leurs paliers.
- **Si le PC redémarre**, le bot s'arrête avec lui : relance `start.bat`.
- **Lancé deux fois**, la seconde fenêtre refuse de démarrer.

## Réglages (`config.toml`)

| Section | Réglage | Rôle |
|---|---|---|
| `[selection]` | `top` | Combien de callers du classement sont examinés (100, au plus 200). Chaque caller de plus coûte une requête à pump.fun |
| | `window` | Période jugée : `daily`, `weekly` (défaut) ou `monthly` |
| | `min_calls` | Nombre minimal de calls sur la période pour être jugé (5) |
| | `min_x2_pct` | Part minimale de calls montés à x2 (60). Plus haut = moins de callers, plus sûrs |
| | `check_month` | Régularité : le caller doit aussi tenir sur 30 jours (`true`) |
| | `month_min_calls` | Sur 30 jours : nombre minimal de calls (10) |
| | `month_min_x2_pct` | Sur 30 jours : part minimale de calls montés à x2 (50) |
| | `refresh_hours` | Délai entre deux sélections (6) |
| | `announce` | Qui est prévenu des entrées et sorties de la liste : `"admins"` (les administrateurs du channel, en privé ; chacun doit avoir fait `/start` au bot), `"channel"` ou `"off"` |
| | `enabled` | `false` : pas de sélection, seuls les comptes `[[accounts]]` sont suivis |
| `[alerts]` | `multiples` | Les paliers annoncés (`[2, 5, 10, 20]`) |
| | `track_hours` | Durée de suivi d'un call après sa publication (72) |
| | `check_s` | Délai entre deux relevés de prix (30, qui est aussi le minimum) |
| | `confirm_ratio` | Second avis avant d'annoncer un palier : écart maximal accepté entre les deux sources de prix, ou avec le relevé précédent si une seule connaît le token (2 = du simple au double ; 0 : aucun contrôle ; au moins 1,1) |
| | `image_from` | Palier à partir duquel l'alerte part avec l'image du call (5 ; 0 : jamais) |
| | `video` | `true` : une vidéo de 7 secondes à la place de l'image, à partir du même palier (`false`). Demande le paquet `imageio-ffmpeg` |
| `[polling]` | `interval_s` | Délai entre deux requêtes à pump.fun, donc entre deux relevés des nouveaux calls (7,5 ; au moins 7,5). Un call est vu en moyenne après la moitié de ce délai |
| | `lookup_timeout_s` | Temps maximal accordé à la fiche du token avant d'envoyer le call (2). Passé ce délai, le call part sans la fiche |
| | `max_age_min` | Âge au-delà duquel un call n'est plus envoyé (30) |
| | `min_position_usd` | Ne relayer que les calls où le caller a mis au moins cette somme (0 : tous) |
| `[live]` | `enabled` | `true` : le bot écoute le canal direct de pump.fun et relève le flux à l'instant où un caller suivi a peut-être fait un call, **quand ce canal est rapide** (voir « Limites à connaître ») |
| | `idle_s` | Canal rapide : relevé de fond du flux, pour rattraper un call que le canal aurait manqué (20 ; entre `interval_s` et 30) |
| | `rpc_url` | RPC Solana qui dit quels callers suivis détiennent un token (lecture seule). Une adresse avec clé se met dans `.env` (`SOLANA_RPC_URL`) |
| `[message]` | `links` | Les liens sous chaque message ; `{mint}` est remplacé par l'adresse du token |
| | `x2_time` | `true` : sous le nom du caller, le temps que mettent d'habitude ses calls à faire x2 (médiane, mesurée par le bot) |
| | `x2_dip` | `true` : dessous, de combien baissent d'habitude les calls sous le prix du call avant de faire x2 : une ligne pour ce caller, une pour tous les callers (médiane, mesurée par le bot, voir « Ce que valent ces chiffres ») |
| `[[accounts]]` | `name`, `wallet` | Comptes toujours suivis, quelle que soit leur réussite (facultatif) |

Un changement de réglage est pris en compte au lancement suivant.

Pour voir les messages sans rien envoyer : `start.bat --console`. Attention, un call
affiché de cette façon est considéré comme traité et ne sera pas envoyé ensuite.

## Limites à connaître

- **Délai.** Avec un relevé toutes les 7,5 s, un call est relayé en moyenne **5 secondes** après sa
  publication (mesuré : 4,5 s de médiane jusqu'à sa détection, puis la fiche du token, plafonnée
  à 2 s, et l'envoi Telegram), au plus 9 secondes environ en régime normal. Pendant le jugement
  de la liste des callers (toutes les 6 heures), les relevés passent à environ 11 s : le délai
  moyen monte alors à 7 secondes. Quand beaucoup de calls sont publiés d'un coup sur le site,
  le relevé prend plusieurs requêtes et le délai s'allonge.
- **Horloge du PC.** L'âge d'un call (« posté il y a 12 s ») est compté à l'heure de
  pump.fun, lue à chaque relevé, et non à celle du PC : le 3 octobre 2026, l'horloge de
  ce PC avait 12 secondes de retard, ce qui faisait paraître chaque call 12 secondes plus
  frais qu'il ne l'était. Le soir du même jour, elle avait 2 heures de retard : le bot
  s'en accommode (calls, paliers et image du call sont datés à l'heure de pump.fun).
- **Cadence plafonnée par pump.fun.** Mesuré le 2 octobre 2026 : une requête toutes les
  15 s a tenu 30 minutes sans blocage ; une toutes les 5 s a été bloquée au bout de
  80 secondes (environ 12 requêtes par minute). pump.fun tolère donc environ 10 requêtes par
  minute : la cadence par défaut de 7,5 s en fait 8, avec une marge. Si un blocage survient quand
  même, le bot attend le délai demandé, **passe seul à 10 s jusqu'au prochain démarrage**, puis
  reprend ; les calls publiés pendant le blocage sont perdus.
- **Vitesse.** Un call est vu en moyenne après la moitié de `interval_s` (3,75 s à 7,5 s), plus le
  temps de publication de pump.fun (moins d'une seconde). Pendant le jugement de la liste des
  callers, le flux passe avant : deux relevés pour une requête de statistiques.
- **Canal direct (`[live]`).** pump.fun pousse lui-même la tête du flux des calls sur un canal que le
  bot peut écouter sans faire de requête. Ce canal donne le token d'un call, pas son auteur : le bot
  regarde sur la blockchain si un caller suivi détient ce token et, si oui, relève le flux tout de
  suite. **Son rythme change, et c'est pump.fun qui le règle** : le 10 octobre 2026 il a envoyé un
  message toutes les 2 s (un call annoncé 1,1 s après sa publication), puis, une heure plus tard, un
  toutes les 15 s, ce qui est plus lent que le relevé. Le bot ne s'y fie que lorsqu'il est rapide ;
  le reste du temps rien ne change. Le journal dit chaque heure combien de temps il a été rapide, et
  `live.bat` montre ce qu'il vaut à l'instant. Accès non officiel, que pump.fun peut fermer.
- **Calls sans position.** Le flux lu par le bot ne contient que les calls dont l'auteur
  détient le token. Un call publié sans position n'est pas vu.
- **Solana uniquement.** Les calls sur d'autres chaînes ne sont pas relayés.
- **Classement « Appels » de pump.fun.** Celui affiché sur la page de classement n'est
  lisible qu'en étant connecté. Le bot utilise à la place le classement public des
  récompenses de calls, puis juge chaque caller sur ses statistiques.
- **API non officielle.** Tout est lu sur l'API qu'utilise le site pump.fun. Elle n'est
  pas documentée : si elle change, le bot l'écrit dans son journal (« illisible ») et il
  faudra l'adapter.
- **Prix.** Les paliers sont calculés avec les prix de DexScreener (Jupiter en secours),
  comparés au prix du call donné par pump.fun. Ces sources peuvent se tromper : un palier
  n'est annoncé que si les deux s'accordent (voir « second avis » plus haut).
- **Liens Terminal et Axiom.** Leurs formats (`trade.padre.gg/trade/solana/<adresse>` et
  `axiom.trade/t/<adresse>?chain=sol`) sont ceux que J7Tracker utilise lui-même ; ils
  n'ont pas été ouverts avec un compte connecté. Si l'un n'ouvre pas le bon token chez
  toi, retire-le de `links`.

## Structure

```
pumpfun-calls-bot/
├── start.bat          # lance le bot (installe au premier lancement)
├── tester.bat         # envoie un call de test pour vérifier le réglage
├── callers.bat        # affiche la liste actuelle des bons callers
├── channels.bat       # donne l'identifiant d'un channel privé
├── image.bat          # aperçu de l'image envoyée aux gros paliers (rien n'est envoyé)
├── video.bat          # aperçu de la vidéo envoyée aux gros paliers si [alerts] video (rien n'est envoyé)
├── live.bat           # écoute le canal direct de pump.fun 2 minutes et dit s'il est rapide (rien n'est envoyé)
├── run.py             # point d'entrée
├── config.toml        # sélection, alertes, cadence, liens
├── .env               # token du bot et channel (jamais partagé)
├── callsbot/
│   ├── bot.py         # les boucles : sélection, relais des calls, paliers
│   ├── selection.py   # la règle « bon caller »
│   ├── pumpfun.py     # lecture de pump.fun : flux des calls, classement, statistiques
│   ├── live.py        # canal direct de pump.fun : les nouveaux calls annoncés sans les demander
│   ├── holders.py     # quels callers suivis détiennent un token (lecture de la blockchain, sans clé)
│   ├── prices.py      # prix actuels des tokens suivis (DexScreener, Jupiter)
│   ├── tokens.py      # fiche du token d'un call (Jupiter, DexScreener en secours)
│   ├── market.py      # nom, logo et bougies d'un token (GeckoTerminal), pour l'image d'un call
│   ├── card.py        # dessin de l'image d'un call (Pillow), à chaque instant de la vidéo
│   ├── video.py       # déroulé de la vidéo d'un call et fabrication du MP4 (ffmpeg)
│   ├── message.py     # mise en forme des messages
│   ├── telegram.py    # envoi, et traduction des erreurs de Telegram
│   ├── inbox.py       # réception locale des tokens envoyés par l'extension Chrome
│   ├── store.py       # mémoire : callers, calls relayés, paliers atteints (SQLite)
│   ├── config.py      # lecture et validation des réglages
│   └── log.py         # journal (console et data/bot.log)
├── extension/         # extension Chrome « Calls Scanner » (à charger dans chrome://extensions)
│   ├── manifest.json  # sites lus (J7Tracker) et droits demandés
│   ├── scanner.js     # repérage des adresses de tokens dans un texte
│   ├── content.js     # lecture de la page : ce qui apparaît de nouveau
│   ├── background.js  # envoi au bot, sur 127.0.0.1
│   └── popup.html/js  # fenêtre de l'extension : état, derniers envois
├── tests/             # tests unitaires (aucun accès réseau)
└── data/              # mémoire et journal (créés au premier lancement)
```

Lancer les tests :

```bash
venv\Scripts\python.exe -m unittest discover -s tests -t .
```

```bash
node --test extension/tests/scanner.test.js
```
