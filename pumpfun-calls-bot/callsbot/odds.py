"""
Chances qu'un call monte à x5, x10 ou x20 : une ligne « 🎲 » ajoutée à chaque nouveau call.

IDÉE (Valentin, 12 octobre 2026) : sur les 331 tokens des 8 premiers jours du channel, 59 % ont fait x2, mais seulement
15 % x5, 6 % x10 et 2 % x20, et ces taux changent beaucoup selon le type de token : plus il est PETIT et JEUNE au moment du
call, plus il a de chances de monter fort (courbe pump.fun et mcap < 20 K : 21 % de x5 ; migré et mcap > 50 K : 9 %).
Ce module met ces taux dans chaque call : « Sur 105 calls comparables : ×5 ≈ 21 % · ×10 ≈ 12 % · ×20 ≈ 5 % ».

COMMENT (volontairement simple : aucun modèle, des TAUX COMPTÉS, parce qu'il n'y a que 7 x20 et 20 x10 dans les données) :
1. Un call est rangé dans une CASE : son stade (courbe pump.fun ou migré) et sa market cap au call (< 20 K, 20 à 50 K, ≥ 50 K).
2. Pour chaque case on connaît combien de calls comparables ont fait x5, x10, x20 : PRIOR (les 8 premiers jours, ci-dessous)
   + l'HISTOIRE PROPRE du bot (ses calls déjà relayés, mûrs : Store.odds_history). Plus le bot relaie de calls, plus ses
   propres chiffres pèsent, et le PRIOR s'efface : le bot s'étalonne tout seul.
3. LISSAGE : une case avec peu de calls n'est pas crue sur parole (3 calls dont 0 x5 ne veut pas dire « 0 % de chance ») ;
   son taux est tiré vers celui de son stade, lui-même tiré vers le taux global, avec un poids `prior_weight` (config.toml).
4. Stade inconnu (fiche du token trop lente) : la case regroupe les deux stades pour la market cap donnée.

CE QUE CE N'EST PAS : une promesse, ni un conseil d'achat. C'est la fréquence observée sur des calls de même type ; la
market cap est celle du call (« x5 » = le prix a TOUCHÉ 5 fois son prix au call à un moment, pas qu'on pouvait encaisser x5).
Les critères (taille, âge, stade) sont liés entre eux : on ne sait pas lequel compte vraiment. Données : un seul channel,
callers déjà sélectionnés, 8 jours : à rafraîchir quand l'historique du bot sera plus long (règle 5 de CLAUDE.md : aucun
chiffre inventé ; ici chaque chiffre est un comptage, avec le nombre de calls comparables affiché).
"""

from __future__ import annotations

from dataclasses import dataclass

LEVELS = (5.0, 10.0, 20.0)  # multiples mesurés (même liste que les paliers d'alerte x5, x10, x20)
EDGES = (20_000.0, 50_000.0)  # frontières des cases de market cap au call, en $
BINS = ("<20K", "20-50K", ">=50K")
STAGES = ("courbe", "migre")  # courbe pump.fun / déjà migré
UNKNOWN = "?"  # stade inconnu

# PRIOR : pour chaque case (stade, market cap au call) : (calls comparables, ont fait x5, ont fait x10, ont fait x20).
# Source : export du channel « Pump Radar » du 12/10/2026, premiers calls du 04/10 au 11/10, un seul call par token, calls de
# plus de 24 h seulement (331 tokens). x5 / x10 / x20 = alerte envoyée par le bot (prix DexScreener, relevé toutes les 30 s).
PRIOR: dict[tuple[str, str], tuple[int, int, int, int]] = {
    ("courbe", "<20K"): (105, 22, 13, 6),
    ("courbe", "20-50K"): (59, 12, 3, 0),
    ("courbe", ">=50K"): (3, 0, 0, 0),
    ("migre", "<20K"): (7, 1, 1, 0),
    ("migre", "20-50K"): (41, 6, 2, 1),
    ("migre", ">=50K"): (113, 10, 1, 0),
}

Counts = list[float]  # [n, k5, k10, k20]


@dataclass(frozen=True)
class Odds:
    key: str  # « courbe|<20K » : la case, gardée avec le call pour étalonner le bot plus tard
    n: int  # nombre de calls comparables (prior + historique du bot)
    p5: float  # chance de x5 (0 à 1)
    p10: float
    p20: float


def stage_of(graduated: bool | None) -> str:
    """Stade du token d'après sa fiche (TokenInfo.graduated) : True migré, False courbe, None inconnu."""
    if graduated is None:
        return UNKNOWN
    return "migre" if graduated else "courbe"


def mcap_bin(mcap_usd: float) -> str:
    for edge, label in zip(EDGES, BINS):
        if mcap_usd < edge:
            return label
    return BINS[-1]


def make_key(stage: str, mcap_usd: float) -> str:
    return f"{stage}|{mcap_bin(mcap_usd)}"


def own_counts(history: list[tuple[str, float]]) -> dict[tuple[str, str], Counts]:
    """
    Compte, par case, les calls déjà relayés par le bot : history = [(clé de case, plus haut multiple atteint)].
    Une clé illisible est ignorée (jamais d'erreur : ça ne doit pas bloquer l'envoi d'un call).
    """
    counts: dict[tuple[str, str], Counts] = {}
    for key, multiple in history:
        stage, _, bin_ = (key or "").partition("|")
        if bin_ not in BINS or stage not in (*STAGES, UNKNOWN):
            continue
        cell = counts.setdefault((stage, bin_), [0, 0, 0, 0])
        cell[0] += 1
        for i, level in enumerate(LEVELS, start=1):
            if (multiple or 0) >= level:
                cell[i] += 1
    return counts


def _cell(stage: str, bin_: str, own: dict[tuple[str, str], Counts]) -> Counts:
    """Comptes d'une case = prior + historique du bot."""
    base = PRIOR.get((stage, bin_), (0, 0, 0, 0))
    extra = own.get((stage, bin_), [0, 0, 0, 0])
    return [base[i] + extra[i] for i in range(4)]


def _sum(cells: list[Counts]) -> Counts:
    return [sum(c[i] for c in cells) for i in range(4)]


def _shrink(cell: Counts, parent_rates: list[float], weight: float) -> list[float]:
    """Taux de la case tirés vers ceux du niveau au-dessus : (k + poids x taux parent) / (n + poids)."""
    return [(cell[i] + weight * parent_rates[i - 1]) / (cell[0] + weight) for i in (1, 2, 3)]


def estimate(stage: str, mcap_usd: float, own: dict[tuple[str, str], Counts] | None = None, prior_weight: float = 20.0) -> Odds:
    """Chances de x5, x10, x20 pour un call de ce stade et de cette market cap au call."""
    own = own or {}
    bin_ = mcap_bin(mcap_usd)
    everything = _sum([_cell(s, b, own) for s in STAGES for b in BINS] + [own.get((UNKNOWN, b), [0, 0, 0, 0]) for b in BINS])
    global_rates = [everything[i] / everything[0] for i in (1, 2, 3)]
    if stage in STAGES:
        stage_total = _sum([_cell(stage, b, own) for b in BINS])
        stage_rates = _shrink(stage_total, global_rates, prior_weight)
        cell = _cell(stage, bin_, own)
        rates = _shrink(cell, stage_rates, prior_weight)
    else:
        # Stade inconnu : tous les calls de cette taille, quel que soit leur stade (y compris ceux dont le stade était inconnu)
        cell = _sum([_cell(s, bin_, own) for s in STAGES] + [own.get((UNKNOWN, bin_), [0, 0, 0, 0])])
        rates = _shrink(cell, global_rates, prior_weight)
    return Odds(make_key(stage, mcap_usd), int(cell[0]), *rates)


def odds_text(odds: Odds) -> str:
    """La ligne affichée : le nombre de calls comparables, les trois chances arrondies, et le rappel que ce n'est pas une promesse."""
    # Moins de 1 % s'écrit « < 1 % » : « 0 % » dirait que c'est impossible, ce qu'aucun comptage ne permet d'affirmer
    chances = " · ".join(f"×{int(level)} " + (f"≈ {round(p * 100)} %" if p >= 0.005 else "< 1 %") for level, p in zip(LEVELS, (odds.p5, odds.p10, odds.p20)))
    return f"Sur {odds.n} calls comparables : {chances} (statistique, pas une promesse)"
