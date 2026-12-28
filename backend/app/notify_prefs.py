"""Preferências de notificação de cada usuário (o que recebe por e-mail e quando).

Padrão de quem nunca mexeu: alarmes na hora ligados e relatório diário às 18h; semanal e
mensal desligados; todas as máquinas que a pessoa enxerga.
"""
from __future__ import annotations

DEFAULTS = {
    "alarms": True,
    "daily": {"on": True, "hour": 18},
    "weekly": {"on": False, "weekday": 0, "hour": 7},  # weekday: 0 = segunda
    "monthly": {"on": False, "hour": 7},               # dia 1 de cada mês
    "machines": "all",                                  # "all" ou lista de ids
}


def _hour(v, default: int) -> int:
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 23:
        raise ValueError("Hora deve ser um número de 0 a 23.")
    return v


def normalize(raw: dict | None) -> dict:
    """Completa com os padrões e valida. ValueError com uma frase curta se algo estiver errado."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ValueError("Preferências inválidas.")
    out = {"alarms": bool(raw.get("alarms", DEFAULTS["alarms"]))}
    for key in ("daily", "weekly", "monthly"):
        d, r = DEFAULTS[key], raw.get(key) or {}
        if not isinstance(r, dict):
            raise ValueError("Preferências inválidas.")
        item = {"on": bool(r.get("on", d["on"])), "hour": _hour(r.get("hour"), d["hour"])}
        if key == "weekly":
            wd = r.get("weekday", d["weekday"])
            if isinstance(wd, bool) or not isinstance(wd, int) or not 0 <= wd <= 6:
                raise ValueError("Dia da semana deve ser de 0 (segunda) a 6 (domingo).")
            item["weekday"] = wd
        out[key] = item
    m = raw.get("machines", "all")
    if m != "all":
        if not isinstance(m, list) or len(m) > 500 or not all(isinstance(i, int) and not isinstance(i, bool) for i in m):
            raise ValueError("Lista de máquinas inválida.")
        m = sorted(set(m))
    out["machines"] = m
    return out
