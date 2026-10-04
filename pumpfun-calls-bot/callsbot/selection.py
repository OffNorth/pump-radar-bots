"""
Qui est un « bon caller » : la règle de sélection, sans rien d'autre.

Un caller du classement est retenu si, sur la période choisie, il a publié assez de calls
et qu'une part suffisante d'entre eux est montée à x2, ET (régularité) s'il tient aussi sur 30 jours.
Il est retiré dès que ce n'est plus vrai.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Selection
from .pumpfun import CallerStats


@dataclass(frozen=True)
class Verdict:
    good: bool
    reason: str


def judge(stats: CallerStats | None, rule: Selection, month: CallerStats | None = None) -> Verdict:
    """
    `stats` : la période jugée (7 jours par défaut). `month` : les 30 jours, pour la régularité.
    Statistiques du mois absentes (pump.fun ne les donne pas) : le critère du mois est ignoré,
    on ne retire personne sur un trou de données.
    """
    period = rule.window_label
    if stats is None:
        return Verdict(False, "statistiques indisponibles sur pump.fun")
    if stats.calls < rule.min_calls:
        plural = "s" if stats.calls > 1 else ""
        return Verdict(False, f"{stats.calls} call{plural} sur {period} (minimum {rule.min_calls})")
    # Jugé sur le pourcentage arrondi, celui qui est affiché : 49,6 % compte pour 50 %
    pct = round(stats.x2_pct)
    summary = f"x2 sur {pct} % de ses {stats.calls} calls sur {period}"
    if pct < rule.min_x2_pct:
        return Verdict(False, f"{summary} (minimum {rule.min_x2_pct:.0f} %)")
    if not rule.check_month or rule.window == "monthly" or month is None:
        return Verdict(True, summary)
    # Régularité : la bonne période doit aussi se retrouver sur 30 jours
    month_pct = round(month.x2_pct)
    month_summary = f"{month_pct} % sur 30 jours ({month.calls} calls)"
    if month.calls < rule.month_min_calls:
        return Verdict(False, f"{summary} mais seulement {month.calls} calls sur 30 jours (minimum {rule.month_min_calls})")
    if month_pct < rule.month_min_x2_pct:
        return Verdict(False, f"{summary} mais {month_summary} (minimum {rule.month_min_x2_pct:.0f} %)")
    return Verdict(True, f"{summary} · {month_summary}")
