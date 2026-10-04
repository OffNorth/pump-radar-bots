# GUIDE-FUSION : comment fusionner les modifications proposées, pas à pas

Ce guide est écrit pour la personne qui reçoit les modifications (et pour son Claude). Il ne suppose aucune connaissance de Git.
**Rien ne change chez toi tant que tu n'as pas fusionné** : les modifications attendent sur des *branches*, pas sur `main`.
Pour chaque modification, l'explication détaillée (pourquoi, comment l'annuler, ce qu'il faut surveiller) est dans `CHANGEMENTS.md`.

> Le plus simple : donne ce fichier à ton Claude et dis-lui « aide-moi à fusionner les pull requests dans l'ordre du guide ».
> Un texte prêt à copier est en bas (section 9).

## 1. Ce qui est proposé

Quatre branches, donc quatre *pull requests* (« PR » : une demande de fusion, que tu peux relire avant d'accepter).
Elles ne sont pas toutes indépendantes : trois d'entre elles sont **empilées** (chacune contient la précédente).

| N° | Branche | Ce que ça fait | Actif dès la fusion ? | Lien pour ouvrir la PR |
|---|---|---|---|---|
| 1 | `valentin/claude-md` | Ajoute `CLAUDE.md` (contexte pour Claude), ce guide, et la règle de tenir `CHANGEMENTS.md` à jour. **Aucun code des bots touché.** | Sans effet sur les bots | https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/claude-md |
| 2 | `valentin/essai-depot` | `abo-bot` : option « essai avec dépôt » (anti-abus) + `CHANGEMENTS.md` | **Non** : désactivé par défaut (`trial_deposit_sol = 0`) | https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/essai-depot |
| 3 | `valentin/selection-callers` | `pumpfun-calls-bot` : 100 callers examinés, seuil 60 %, contrôle sur 30 jours, README à jour | **Oui** (au prochain lancement du bot) | https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/selection-callers |
| 4 | `valentin/vitesse-relais` | `pumpfun-calls-bot` : relevé toutes les 7,5 s, flux prioritaire, fiches de token en parallèle, repli automatique | **Oui** (au prochain lancement du bot) | https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/vitesse-relais |

Schéma de dépendance :

```
main ──── 1. claude-md                       (indépendante)
  └────── 2. essai-depot ── 3. selection-callers ── 4. vitesse-relais     (empilées : 3 contient 2, 4 contient 2 et 3)
```

Un changement des bots n'est pris en compte qu'**au prochain lancement** (`start.bat`) : relance les bots après la fusion.

## 2. Deux façons de fusionner

**Façon A : tout d'un coup (rapide).** Fusionne la PR **1**, puis la PR **4**. La PR 4 contient déjà les changements des PR 2 et 3 : ils arrivent tous
ensemble. Tu les relis quand même séparément dans l'onglet « Commits » de la PR 4 (un commit par sujet). C'est le choix le plus rapide ; tout ce qui est
« Oui » ci-dessus devient actif d'un coup.

**Façon B : une par une (conseillé si tu veux tout relire).** Fusionne dans l'ordre **1, 2, 3, 4**. Après la fusion de la 2, la PR 3 n'affiche plus que ses
propres changements (GitHub s'ajuste tout seul) ; idem pour la 4 après la 3. Tu peux t'arrêter après n'importe quelle étape : ce qui est fusionné marche tout seul.

## 3. Pas à pas sur GitHub (dans le navigateur)

Fais ceci pour chaque PR, dans l'ordre choisi :

1. Ouvre le lien de la PR du tableau (section 1). GitHub affiche « Open a pull request » : clique **Create pull request** (si elle n'existe pas encore).
   Vérifie que la ligne du haut dit : **base : `main`** ← **compare : la branche**.
2. Lis l'explication correspondante dans `CHANGEMENTS.md` (la plus récente en haut).
3. Onglet **Files changed** : tu vois, ligne par ligne, ce qui change (rouge = retiré, vert = ajouté). Onglet **Commits** : un commit par sujet.
4. Si tout te va : clique le gros bouton vert **Merge pull request**.
   **IMPORTANT : dans la petite flèche à côté du bouton, choisis « Create a merge commit »** (c'est le choix par défaut, ne le change pas).
   **N'utilise jamais « Squash and merge » ni « Rebase and merge »** : sur des branches empilées, ils font apparaître des conflits sur les PR suivantes.
5. Clique **Confirm merge**. C'est fait. (Le bouton « Delete branch » qui apparaît ensuite est facultatif : le plus simple est de ne pas le cliquer
   et de laisser les branches en place jusqu'à la fin.)

Si tu n'es pas d'accord avec quelque chose : écris un commentaire sur la ligne concernée (dans « Files changed »), ou clique **Close pull request**.
Rien n'est perdu et `main` n'est pas touché.

## 4. Tester AVANT de fusionner (facultatif, recommandé pour les PR 3 et 4)

Dans un terminal, dans le dossier du dépôt :

```bash
git fetch
git checkout valentin/vitesse-relais
```

Puis, **dans chaque dossier de bot**, lance les tests (ils n'utilisent ni vrai Telegram ni vrai réseau) :

```bash
cd pumpfun-calls-bot
py -m unittest discover -s tests -t .
cd ../abo-bot
py -m unittest discover -s tests -t .
```

Résultat attendu pour `valentin/vitesse-relais` : **130 tests OK** pour `pumpfun-calls-bot`, **35 tests OK** pour `abo-bot`. Pour revenir à ta version :
`git checkout main`.

Pour essayer le bot des calls sans rien envoyer à Telegram : `pumpfun-calls-bot\start.bat --console` (attention : un call affiché ainsi est considéré
comme traité et ne sera pas renvoyé ensuite).

## 5. Après la fusion : mettre ton ordinateur à jour

```bash
git checkout main
git pull
```

Puis **relance les bots** (`start.bat` dans chaque dossier). Si tu as modifié toi-même `config.toml` (wallet, contact, liste de comptes…) sans l'avoir
enregistré dans Git, `git pull` peut refuser : dis à ton Claude « j'ai des réglages locaux, fais le pull sans les perdre » (il fera un `git stash`, puis
le `pull`, puis `git stash pop`).

Fichiers de réglage touchés par les PR (à relire après la fusion) :
- `pumpfun-calls-bot/config.toml` : `top`, `min_x2_pct`, `check_month`, `month_min_*`, `interval_s`, `lookup_timeout_s` (PR 3 et 4).
- `abo-bot/config.toml` : `trial_deposit_sol` (PR 2, à 0 : sans effet tant que tu ne le changes pas).

## 6. Si GitHub dit « This branch has conflicts that must be resolved »

Un conflit veut dire que **deux personnes ont modifié les mêmes lignes**. Ce n'est pas grave et rien n'est perdu.
1. Ne clique pas sur « Resolve conflicts » au hasard. Dis à ton Claude : « la PR `<nom>` a des conflits, résous-les sans perdre mes réglages personnels ».
2. Les fichiers qui risquent d'entrer en conflit : `config.toml` (les deux bots), `README.md`, `.gitignore`, `CHANGEMENTS.md`.
3. Règle d'or : **garde toujours tes réglages personnels** (wallet d'abonnement, contact, liste de comptes, token) **et** les nouvelles lignes de la PR.
4. Si la PR concernée est la 3 ou la 4 et que la 2 n'est pas encore fusionnée, fusionne d'abord la 2 : le conflit disparaît le plus souvent.

## 7. Annuler une fusion

- **Sur GitHub :** ouvre la PR déjà fusionnée, clique **Revert** (en bas de la PR). GitHub crée une nouvelle PR qui défait proprement tout ; fusionne-la.
- **Sans toucher à Git (plus rapide, pour un réglage) :** remets l'ancienne valeur dans `config.toml` puis relance le bot. Le tableau « Comment l'annuler »
  de chaque entrée de `CHANGEMENTS.md` donne les valeurs d'origine. Exemples : `interval_s = 10`, `top = 50`, `check_month = false`, `trial_deposit_sol = 0`.
- **Si pump.fun bloque le bot** (message « pump.fun limite les requêtes » dans la console) : le bot se met seul à 10 s ; si ça revient souvent, mets `interval_s = 10`.

## 8. Vérifications après avoir tout fusionné et relancé

- [ ] Les deux bots démarrent sans message d'erreur de configuration (sinon la console dit quelle ligne de `config.toml` corriger).
- [ ] `abo-bot\verifier.bat` : bot, groupe, droits et wallet sont OK.
- [ ] `pumpfun-calls-bot` : dans la console, « Sélection : 100 callers du classement à juger ». Attendre 25 à 40 minutes, puis `callers.bat` donne la liste réelle
      (il y aura probablement moins de callers qu'avant : le critère est plus strict).
- [ ] Après quelques heures : aucun message « **Cadence ramenée** » dans la console. S'il apparaît, pump.fun a bloqué la cadence rapide : le bot est déjà
      repassé à 10 s ; mets `interval_s = 10` pour que ce soit permanent.
- [ ] **À mesurer à la main** (pas mesuré par les tests) : le délai réel entre « Call posté il y a X s » et l'arrivée du message dans le channel.
- [ ] `trial_deposit_sol` : ne l'active que si tu es d'accord avec ses effets (membres sans essai sortis, dépôt acquis). Premier essai conseillé avec un dépôt minuscule
      et un compte à toi.

## 9. Texte à copier-coller pour ton Claude

> Lis `CLAUDE.md`, `CHANGEMENTS.md` et `GUIDE-FUSION.md` à la racine du dépôt. Quatre pull requests sont proposées par Valentin (branches `valentin/claude-md`,
> `valentin/essai-depot`, `valentin/selection-callers`, `valentin/vitesse-relais`). Explique-moi simplement ce que chacune change et ce que j'y gagne ou risque,
> puis aide-moi à les fusionner dans l'ordre du guide (« Create a merge commit », jamais squash). Avant chaque fusion, vérifie que les tests passent pour les
> deux bots. Ne touche pas à `.env` ni à mes réglages personnels, et ne publie rien sur GitHub sans mon accord.

## 10. Mini-glossaire Git

| Mot | Sens |
|---|---|
| **branche** | Une version parallèle du projet où l'on travaille sans toucher à `main`. |
| **`main`** | La version de référence du projet, celle qui tourne chez toi. |
| **commit** | Un enregistrement de modifications, avec un message qui dit pourquoi. |
| **pull request (PR)** | Une demande de fusionner une branche dans `main`, avec relecture possible. |
| **merge commit** | Une fusion qui garde tout l'historique (le bon choix ici). |
| **conflit** | Deux modifications des mêmes lignes : il faut choisir ce qu'on garde. |
| **`git pull`** | Récupérer sur ton PC ce qui a changé sur GitHub. |
| **`git stash`** | Mettre de côté tes modifications non enregistrées, le temps de faire un `pull`. |
