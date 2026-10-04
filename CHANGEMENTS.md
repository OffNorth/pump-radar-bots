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

## 2026-10-04 : `CLAUDE.md` : contexte partagé pour Claude

- **Branche / pull request :** `valentin/claude-md` — https://github.com/OffNorth/pump-radar-bots/pull/new/valentin/claude-md
- **Auteur :** Valentin, avec Claude.
- **État :** proposé, pas encore fusionné.

### Pourquoi
Chacun de vous travaille avec son propre Claude, et les conversations ne se partagent pas. `CLAUDE.md` est lu automatiquement
par Claude Code à l'ouverture du dossier : il donne aux deux Claude la même description du projet et les mêmes règles.

### Ce que ça change
- Ajoute `CLAUDE.md` à la racine : but des deux bots, structure, commandes, règles de sécurité (jamais de `.env` ni de clé dans
  Git), règles pour travailler à deux, et un journal des décisions.
- Modifie `.gitignore` d'une ligne (`!/CLAUDE.md`) : ton `.gitignore` ignore tout sauf une liste de fichiers, donc sans cette
  ligne le nouveau fichier n'aurait pas été suivi par Git.
- **Aucun code des bots n'est touché.**

### Comment l'annuler
Revert de la pull request (voir plus haut). Aucun effet sur les bots.
