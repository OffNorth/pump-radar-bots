# Portier du channel payant

Le bot garde l'entrée d'un channel (ou groupe) Telegram privé :

1. **Essai gratuit** de 7 jours, une seule fois par compte Telegram.
2. **Abonnement en SOL** ensuite : le bot propose les formules, donne un montant à envoyer et valide le paiement tout seul.
3. **Exclusion automatique** de ceux dont l'accès est terminé, avec rappels 48 h et 24 h avant.

## Mise en route

1. Ouvre `config.toml` et mets ton adresse Solana dans `[payment] wallet`. Prends un wallet réservé aux abonnements, pas ton wallet de trading.
2. Double-clique `verifier.bat` : il contrôle le bot, le channel, les droits et le wallet sans rien changer.
3. Double-clique `start.bat`. La fenêtre doit rester ouverte : bot arrêté, personne n'est sorti et aucun paiement n'est validé (tout est rattrapé au redémarrage).
4. Ouvre ton bot en privé et envoie `/start` : c'est là qu'il te prévient à chaque paiement.

Sans rien mettre dans `.env`, le bot reprend le token et le channel du bot des calls (`..\pumpfun-calls-bot\.env`). Les deux bots tournent en même temps sans se gêner ; seul `channels.bat` du bot des calls est à éviter pendant que celui-ci tourne.

Le bot doit être administrateur du channel avec les droits « bannir des utilisateurs » et « inviter par lien ». Le channel doit être privé.

## Essai avec dépôt (anti-abus, facultatif)

Par défaut l'essai est gratuit : quelqu'un peut en refaire un avec un autre compte Telegram. Pour l'éviter,
mets `trial_deposit_sol = 0.05` (par exemple) dans `config.toml`, section `[access]` :

1. À `/start`, la personne ne reçoit plus l'essai : le bot lui propose de l'activer avec un dépôt (bouton « Activer l'essai »).
2. Elle envoie le montant exact demandé (unique, comme pour un abonnement). Le bot le valide tout seul.
3. L'essai démarre alors, avec son lien d'entrée. Le dépôt est **déduit de son premier abonnement**.
4. **Un wallet = un essai.** Si un wallet déjà utilisé revient avec un autre compte Telegram, l'essai n'est pas activé : le bot te prévient avec l'adresse et la transaction, à toi de rembourser ou de faire `/offrir`.

À savoir : les membres déjà dans le groupe sans essai sont sortis dès l'activation (comme à la fin d'un essai).
Le dépôt reste acquis même si la personne ne s'abonne jamais ensuite. Remets `0` pour revenir à l'essai gratuit.

## Ce que voit un membre

- Il ouvre le bot et envoie `/start` : il reçoit un lien d'entrée personnel (une seule utilisation) et son essai démarre.
- Avant la fin, le bot lui rappelle l'échéance avec les formules en boutons.
- Il choisit une formule : le bot lui donne un montant précis, par exemple `1.0001` SOL, et ton adresse. Ce montant est unique : c'est lui qui dit de qui vient le paiement.
- Environ une minute après l'envoi, le bot confirme et prolonge l'accès. Le temps acheté s'ajoute à ce qu'il reste.
- Sans paiement à l'échéance, il est sorti du channel (pas banni : il revient dès qu'il paie).

Le lien à partager pour vendre l'accès est donc celui du bot : `https://t.me/<nom_du_bot>`.

Quelqu'un qui entre par un autre lien est traité pareil : essai s'il n'en a jamais eu, sortie immédiate si son accès est terminé.

## Tes commandes (en privé avec le bot)

Les administrateurs du channel ne paient pas et ne sont jamais sortis.

| Commande | Effet |
|---|---|
| `/members` (ancien nom : `/abonnes`) | Trois groupes (essai, abonnés, expirés) triés par échéance, 🔴/🟠 si moins de 24 h / 48 h, et le total encaissé ; coupé en plusieurs messages si la liste est longue |
| `/gift @username 30` (ancien nom : `/offrir`) | Ajoute 30 jours à quelqu'un (ou son identifiant, qu'il obtient avec `/id`) |
| `/remove @username` (ancien nom : `/retirer`) | Coupe l'accès de quelqu'un et le sort |
| `/callers` | Combien de callers sont **réellement relayés** par le bot des calls (au moins le seuil `min_x2_pct` de son `config.toml`), les 15 meilleurs, et ceux qui attendent d'être retirés |
| `/stats` | Calls relayés (24 h, 7 jours), taux de x2 observé sur les calls de plus de 3 jours, abonnés et SOL encaissés |
| `/status` (ancien nom : `/etat`) | Le bot des calls est-il en marche ? (dernier call vu, dernier call relayé, dernière sélection) |
| `/help` (ancien nom : `/aide`) | Rappelle cette liste |

`/callers`, `/stats` et `/status` lisent la mémoire du bot des calls (`pumpfun-calls-bot/data/callers.db`) **en lecture seule** :
les deux bots doivent être dans des dossiers voisins, ou il faut régler `[calls_bot] db_path` dans `config.toml`.
Le taux de x2 de `/stats` ne compte que les calls relayés il y a 3 à 7 jours (suivi de 72 h terminé) et n'apparaît qu'à partir
de 10 calls ; « x2 » veut dire que le prix a touché x2 depuis le prix du call, pas qu'on pouvait encaisser x2.

## Limites à connaître

- **Abonnés déjà présents** : Telegram ne donne pas à un bot la liste des abonnés d'un channel. Ceux qui étaient là avant le premier lancement restent invisibles pour le bot, donc jamais sortis. Retire-les à la main, ou pars d'un channel neuf. Dans un groupe, ils sont repérés dès qu'ils écrivent (`enroll_on_message`).
- **Montant exact** : un paiement d'un autre montant (exchange qui retire ses frais, arrondi) n'est attribué à personne. Le bot te prévient avec l'adresse de l'expéditeur, et tu crédites à la main avec `/offrir`.
- **SOL uniquement** : les USDC ou autres tokens envoyés au wallet ne sont pas vus.
- **Essai par compte Telegram** : quelqu'un peut refaire un essai avec un autre compte.

## Fichiers

- `config.toml` : essai, formules, wallet, rappels.
- `data/abonnes.db` : les membres, les commandes, les paiements. À sauvegarder.
- `data/bot.log` : le journal.
- Tests : `venv\Scripts\python.exe -m unittest discover -s tests -t .`
