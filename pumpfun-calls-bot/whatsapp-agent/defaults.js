// Réglages par défaut, partagés par background.js et popup.js (modifiables dans la fenêtre de l'extension).
const DEFAULTS = {
  enabled: true,
  // Nom exact du contact de l'agent dans WhatsApp, ou son numéro avec indicatif (+33…)
  contact: "",
  // Pause minimale entre deux questions envoyées sur WhatsApp, en secondes (10 au moins)
  intervalSec: 15,
  // Attente maximale de la réponse de l'agent, en secondes (10 à 300). Le bot oublie une question après 7 minutes.
  replyTimeoutSec: 90,
};

// Boîte de réception du bot des calls, sur ce PC (port fixe, comme l'extension Calls Scanner)
const BOT = "http://127.0.0.1:8790";
