# Extension « Pump Radar → WhatsApp agent »

Pose chaque call relayé par le bot des calls à ton **agent IA sur WhatsApp**, et rend sa réponse au bot, qui la publie
dans le channel **en réponse au message du call** (titre « AI take », mention « Automatic AI opinion, not financial advice. »).
La partie WhatsApp vient de l'extension Paff4 (OffNorth/Paff4) ; l'écoute des migrations et l'envoi Telegram de Paff4
sont remplacés par un dialogue avec le bot : **le token Telegram n'est jamais dans l'extension.**

```
bot des calls ──call──▶ channel Telegram
      │  (file [agent])                ▲
      ▼                                │ réponse publiée par le bot, sous le call
extension ──question──▶ agent WhatsApp ─┘ (l'extension la rend au bot)
```

## Installation

1. Dans `pumpfun-calls-bot/config.toml`, section `[agent]` : `enabled = true` (et `[extension] enabled = true`), puis relance le bot.
2. Dans Chrome : `chrome://extensions`, **Mode développeur**, **Charger l'extension non empaquetée**, choisis ce dossier `whatsapp-agent`.
3. Ouvre [web.whatsapp.com](https://web.whatsapp.com), connecte-toi et **laisse l'onglet ouvert** (une seule fenêtre WhatsApp Web).
4. Clique sur l'icône de l'extension : écris le **contact de l'agent** (nom exact dans WhatsApp, ou numéro `+33…`), **Save**.
5. **Ask a test question** : la question part à l'agent et sa réponse s'affiche dans la fenêtre. Rien n'est publié.

## Ce qu'il faut savoir

- La question posée se règle dans `config.toml` (`[agent] template`). La réponse est publiée **telle quelle** : demande-la
  en anglais, comme le reste du channel. Le bot ne peut pas vérifier ce que dit l'agent (règle 5 de `CLAUDE.md`) : la mention
  « not financial advice » est fixe.
- Le call part toujours sur Telegram **sans attendre** l'agent. Une question pas encore posée après `max_age_min` (5 min) est
  abandonnée. Sans réponse après le délai réglé dans la fenêtre (90 s), rien n'est publié.
- L'extension tape dans WhatsApp Web comme si tu le faisais : pendant ce temps, n'écris pas dans cet onglet.
- Elle est **fragile** comme toute extension qui lit une page : si WhatsApp change sa page, elle ne trouve plus la zone de texte
  (l'erreur s'affiche dans la fenêtre).
- Un redémarrage du bot oublie les questions en cours : leurs réponses éventuelles ne sont pas publiées.
