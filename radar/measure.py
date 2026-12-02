"""Return after costs, and the scorecard for the daily report. Pure logic, no I/O."""
from __future__ import annotations

from statistics import mean, median


def net_return(p_entry: float, p_exit: float, fee_pct: float, slip_pct: float) -> float:
    """Net return as a fraction, as if you bought at p_entry and sold at p_exit,
    paying fee + slippage on BOTH the buy and the sell.
    p_exit = 0 (rug / no price) gives -100 %."""
    if p_entry <= 0:
        raise ValueError("entry price must be > 0")
    f, s = fee_pct / 100, slip_pct / 100
    bought = (1 - f) / (p_entry * (1 + s))      # tokens per 1 USD spent
    got_back = bought * max(p_exit, 0) * (1 - s) * (1 - f)
    return got_back - 1


def due_horizons(alert: dict, now: int, horizons_h: list[int]) -> list[int]:
    done = alert.get("results", {})
    return [h for h in horizons_h
            if str(h) not in done and now >= alert["detected_ts"] + h * 3600]


def scorecard(alerts: list[dict], horizon_h: int) -> dict | None:
    rs = [a["results"][str(horizon_h)]["net"] for a in alerts
          if str(horizon_h) in a.get("results", {})]
    if not rs:
        return None
    return {
        "n": len(rs),
        "win_rate": sum(r > 0 for r in rs) / len(rs),
        "median": median(rs),
        "mean": mean(rs),
        "best": max(rs),
        "worst": min(rs),
        "rugs": sum(r <= -0.99 for r in rs),
    }


def verdict(card: dict | None, min_n: int) -> str:
    if not card or card["n"] < min_n:
        n = card["n"] if card else 0
        return f"For tidlig å si ({n}/{min_n} varsler målt)."
    if card["median"] > 0 and card["mean"] > 0:
        return "Ser lovende ut etter kostnader – fortsett å måle før du bruker ekte penger."
    if card["mean"] > 0 >= card["median"]:
        return ("De fleste varslene taper; snittet er positivt bare pga. noen få store vinnere. "
                "Høy risiko – du må treffe vinnerne for å tjene.")
    return "Ingen fordel etter kostnader så langt. Signalet slår ikke å la være."
