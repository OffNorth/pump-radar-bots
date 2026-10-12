"""
Chances qu'UN call précis monte à x5, x10 ou x20 : la ligne « 🎲 » de chaque nouveau call, qui s'étalonne toute seule.

IDÉE (Valentin, 12 octobre 2026) : pas un taux pour tout le bot, mais « CE call a 24 % de faire x5 ». Sur les 331 premiers
tokens du channel, 59 % ont fait x2, 15 % x5, 6 % x10, 2 % x20, et ces taux dépendent du call : plus le token est petit et
jeune au moment du call, plus il a de chances de monter fort ; un caller plus régulier aussi, un peu.

COMMENT (une régression logistique, c'est-à-dire une somme pondérée de 5 critères transformée en pourcentage) :
- Critères du call, tous connus au moment de l'envoi : market cap au call (en log), stade (courbe pump.fun ou migré), % de x2 du caller
  sur 7 jours, nombre de détenteurs (en log), liquidité (en log). Un critère inconnu (fiche du token trop lente…) est neutre : il
  prend la valeur moyenne et ne pousse ni vers le haut ni vers le bas.
- Chaque critère est centré et réduit (MU / SD, figés) : les poids sont comparables entre eux.
- x5 et x10 ont chacun leurs poids. x20 (7 cas seulement dans les données de départ : aucun modèle n'est possible) est déduit
  de x10 : chance de x10 × part des x10 qui ont aussi fait x20 (comptée, avec ses propres calls ajoutés).
- Les poids de DÉPART viennent des 331 premiers tokens du channel (8 premiers jours, export du 12/10/2026). Vérifié en
  validation croisée (5 plis, 3 tirages) : ce modèle bat la table « stade × market cap » (x5 : log-loss 0,414 contre 0,428 ; x10 :
  0,217 contre 0,219) et le taux unique (0,433 ; 0,231). La capacité à départager les calls reste MODESTE (AUC 0,63 pour x5, 0,72 pour x10 :
  0,5 = hasard, 1 = parfait). Dans les 331 calls, les chances annoncées vont de 3 % à 33 % pour x5, avec un taux réel proche par quart
  (prédit 8 / 13 / 17 / 24 %, réel 4 / 15 / 18 / 25 %).

S'ÉTALONNER TOUT SEUL : toutes les `refit_hours` heures, le bot reprend ses propres calls relayés (mûrs : plus de `mature_hours` heures,
prix relevé au moins une fois, un seul call par token), regarde lesquels ont vraiment fait x5 / x10 / x20 et REFAIT les poids
(`fit_own`). Les poids de départ ne disparaissent pas d'un coup : ils pèsent `prior_weight` calls fictifs, de moins en moins face à l'histoire
du bot, qui grossit chaque jour. Le modèle étalonné est gardé dans la table `meta` (clé `odds_model`) : il survit à un redémarrage.

CE QUE CE N'EST PAS : une promesse, ni un conseil d'achat. « ×5 » = le prix a TOUCHÉ 5 fois son prix au call à un moment, pas qu'on pouvait
encaisser x5. Les critères sont liés entre eux (petit = jeune = peu de détenteurs = courbe) : on ne sait pas lequel compte vraiment.
Un seul channel, des callers déjà sélectionnés, 8 jours au départ. Règle 5 de CLAUDE.md : aucun chiffre inventé, tout est mesuré.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

FEATURES = ("mcap", "courbe", "pct7", "holders", "liq")  # ordre des critères (et des poids W5 / W10 après le biais)
LEVELS = (5.0, 10.0, 20.0)  # multiples mesurés (comme les paliers d'alerte)

# Moyenne et écart-type de chaque critère (transformé) sur les 331 tokens de départ : sert à centrer-réduire. Figés : le modèle
# étalonné par le bot reste dans le même repère que celui de départ.
MU = (4.61191, 0.50453, 0.72598, 2.38882, 4.05748)
SD = (0.55505, 0.49998, 0.09991, 0.45262, 0.33398)

# Poids de DÉPART (biais, puis un poids par critère centré-réduit), régression logistique ridge (λ = 0,1) sur les 331 tokens.
# Lecture : mcap, détenteurs et liquidité plus grands = moins de chance ; courbe pump.fun et caller plus régulier = plus de chance.
W5 = (-1.7844, -0.1903, 0.0587, 0.1613, -0.1366, -0.1309)
W10 = (-2.8264, -0.2009, 0.1179, 0.0002, -0.2184, -0.1326)
START_N = 331  # calls derrière les poids de départ
START_K10, START_K20 = 20, 7  # parmi eux : x10 et x20 (pour la part des x10 qui font x20)

MIN_P, MAX_P = 0.002, 0.90  # une chance n'est jamais affichée comme impossible (0 %) ni comme certaine


@dataclass(frozen=True)
class Model:
    w5: tuple = W5
    w10: tuple = W10
    k10: int = START_K10  # calls ayant fait x10 (départ + bot)
    k20: int = START_K20  # dont ceux qui ont fait x20
    n: int = START_N  # nombre de calls derrière ce modèle (départ + bot)
    own_n: int = 0  # dont calls propres du bot
    fitted_ts: float = 0.0  # dernier étalonnage (0 : poids de départ)

    def to_json(self) -> str:
        return json.dumps({"w5": self.w5, "w10": self.w10, "k10": self.k10, "k20": self.k20, "n": self.n, "own_n": self.own_n, "fitted_ts": self.fitted_ts})


@dataclass(frozen=True)
class Odds:
    n: int  # nombre de calls derrière le modèle
    p5: float  # chance de x5 (0 à 1)
    p10: float
    p20: float


def load_model(raw: str | None) -> Model:
    """Le modèle gardé en base ; poids de départ si rien, ou si ce qui est gardé est illisible (jamais d'erreur : ça ne doit pas bloquer un call)."""
    try:
        d = json.loads(raw) if raw else None
        if not d:
            return Model()
        w5, w10 = tuple(float(x) for x in d["w5"]), tuple(float(x) for x in d["w10"])
        if len(w5) != len(FEATURES) + 1 or len(w10) != len(FEATURES) + 1 or not all(map(math.isfinite, (*w5, *w10))):
            return Model()
        return Model(w5, w10, int(d["k10"]), int(d["k20"]), int(d["n"]), int(d["own_n"]), float(d["fitted_ts"]))
    except (ValueError, KeyError, TypeError):
        return Model()


def stage_of(graduated: bool | None) -> float | None:
    """Critère « courbe » d'après la fiche du token (TokenInfo.graduated) : 1 courbe pump.fun, 0 migré, None inconnu."""
    return None if graduated is None else (0.0 if graduated else 1.0)


def raw_features(mcap_usd: float, courbe: float | None, pct7: float | None, holders: int | None, liq: float | None) -> dict:
    """Les critères bruts d'un call, tels qu'ils sont gardés avec lui (colonne calls.odds_feat) : None = inconnu."""
    return {"mcap": mcap_usd, "courbe": courbe, "pct7": pct7, "holders": holders, "liq": liq}


def _transform(name: str, value: float) -> float:
    if name == "mcap":
        return math.log10(max(value, 1.0))
    if name == "pct7":
        return value / 100.0
    if name in ("holders", "liq"):
        return math.log10(max(value, 0.0) + 1.0)
    return value  # courbe : 0 ou 1


def _z(raw: dict) -> list[float]:
    """Critères centrés-réduits ; un critère inconnu vaut 0 (la moyenne : neutre)."""
    out = []
    for i, name in enumerate(FEATURES):
        value = raw.get(name)
        try:
            out.append(0.0 if value is None else (_transform(name, float(value)) - MU[i]) / SD[i])
        except (TypeError, ValueError):
            out.append(0.0)
    return out


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, x))))


def predict(model: Model, raw: dict) -> Odds:
    """Chances de x5, x10, x20 d'un call décrit par ses critères bruts."""
    z = _z(raw)
    p5 = _sigmoid(model.w5[0] + sum(w * v for w, v in zip(model.w5[1:], z)))
    p10 = _sigmoid(model.w10[0] + sum(w * v for w, v in zip(model.w10[1:], z)))
    p5 = min(MAX_P, max(MIN_P, p5))
    p10 = min(p5, max(MIN_P, p10))  # x10 suppose x5 : jamais plus probable
    share20 = (model.k20 + 1) / (model.k10 + 2)  # part des x10 qui font x20, lissée
    p20 = min(p10, max(MIN_P, p10 * share20))
    return Odds(model.n, p5, p10, p20)


def fit_own(prior: Model, rows: list[tuple[dict, float]], kappa: float, now: float, iters: int = 250, lr: float = 0.3, cap: int = 3000) -> Model:
    """
    Refait les poids avec l'histoire du bot : rows = [(critères bruts du call, plus haut multiple atteint)], les plus anciens d'abord.
    Descente de gradient sur la perte logistique, avec un rappel vers les poids `prior` de force `kappa` (en calls fictifs) :
    avec peu de calls propres on reste près du départ, avec beaucoup on suit les données du bot. Aucun appel au réseau ni à la base.
    """
    rows = rows[-cap:]
    n = len(rows)
    if n == 0:
        return prior
    zs = [_z(raw) for raw, _ in rows]
    # Pas de descente réduit quand le rappel vers le départ est fort (kappa / n grand) : sinon l'étalonnage diverge (vu en test avec kappa = 100000
    # et 400 calls : poids de l'ordre de 1e134). Avec ce pas, le rappel ajoute au plus une courbure de kappa / n, jamais plus que ce que le pas supporte.
    step = lr / (1.0 + kappa / n)
    new = {}
    for level, w0 in ((5.0, prior.w5), (10.0, prior.w10)):
        ys = [1.0 if (m or 0) >= level else 0.0 for _, m in rows]
        w = list(w0)
        for _ in range(iters):
            grad = [0.0] * len(w)
            for z, y in zip(zs, ys):
                e = _sigmoid(w[0] + sum(wi * zi for wi, zi in zip(w[1:], z))) - y
                grad[0] += e
                for j, zj in enumerate(z, start=1):
                    grad[j] += e * zj
            w = [wi - step * (g / n + (kappa / n) * (wi - w0i)) for wi, g, w0i in zip(w, grad, w0)]
        if not all(math.isfinite(wi) for wi in w):
            return prior  # étalonnage non fini : jamais de modèle cassé, le modèle en cours est gardé
        new[level] = tuple(w)
    own10 = sum(1 for _, m in rows if (m or 0) >= 10)
    own20 = sum(1 for _, m in rows if (m or 0) >= 20)
    return Model(new[5.0], new[10.0], START_K10 + own10, START_K20 + own20, START_N + n, n, now)


def own_rows(history: list[tuple[str, float]]) -> list[tuple[dict, float]]:
    """[(critères en JSON, multiple)] lus dans la base -> [(critères, multiple)] ; une ligne illisible est ignorée."""
    rows = []
    for text, multiple in history:
        try:
            raw = json.loads(text)
            if isinstance(raw, dict) and raw.get("mcap"):
                rows.append((raw, float(multiple or 0)))
        except (ValueError, TypeError):
            continue
    return rows


def pct(p: float) -> str:
    """Un pourcentage entier ; sous 0,5 % on écrit « < 1 % » : « 0 % » dirait que c'est impossible, ce qu'aucun comptage ne permet d'affirmer."""
    whole = round(p * 100)
    return f"≈ {whole} %" if whole >= 1 else "< 1 %"


def odds_text(odds: Odds) -> str:
    """La ligne affichée : les trois chances de CE call, le nombre de calls derrière le modèle, et le rappel que ce n'est pas une promesse."""
    chances = " · ".join(f"×{int(level)} {pct(p)}" for level, p in zip(LEVELS, (odds.p5, odds.p10, odds.p20)))
    return f"Chances de ce call : {chances} (estimation sur {odds.n} calls passés, pas une promesse)"
