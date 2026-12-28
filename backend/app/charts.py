"""Gráfico livre: catálogo das variáveis que dá para desenhar e os dados de cada uma.

A Senhora Chen escolhe pelo nome do dia a dia ("temperatura do bico", "ciclo", "peças");
os números vêm sempre do histórico gravado pelo Monitor. Só leitura.
"""
from __future__ import annotations

import time
import unicodedata
from dataclasses import dataclass, field

from .compare import machine_buckets
from .tags import KPI_META

MAX_VARS = 4
MAX_UNITS = 2


@dataclass
class Var:
    key: str
    label: str
    unit: str
    kind: str  # "bar" (contador somado por intervalo) ou "line" (valor ao longo do tempo)
    words: list[str] = field(default_factory=list)


class ChartError(ValueError):
    pass


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return " ".join("".join(ch for ch in s if not unicodedata.combining(ch)).replace("-", " ").split())


_LINE_GROUPS = ("ciclo", "qualidade")
_FILLER = {"de", "do", "da", "dos", "das", "o", "a", "os", "as", "no", "na", "em", "hoje", "ontem", "agora",
           "atual", "ultimas", "ultimos", "horas", "hora", "dias", "semana", "turno", "por", "real", "medio", "media"}
_ALIASES = {
    "CycleMonitor": ["ciclo", "tempo de ciclo", "ciclo medio"],
    "InjectMaxPress": ["pressao de injecao", "pressao"],
    "InjectEndLastPos": ["colchao"],
    "PlastLastTime": ["dosagem"],
    "ColdLastTime": ["resfriamento"],
    "TempOilNow": ["oleo", "temperatura do oleo"],
}


def catalog(zones, known: set[str] | None = None) -> list[Var]:
    """Variáveis desta máquina. `zones` = zonas do canhão da máquina (rótulo, tag real, ...)."""
    out = [
        Var("pecas", "Peças produzidas", "pç", "bar", ["pecas", "producao", "pecas produzidas", "pecas por hora"]),
        Var("refugo", "Peças ruins", "pç", "bar", ["refugo", "pecas ruins", "perdas"]),
    ]
    for label, tag, *_ in zones:
        words = [f"temperatura {label}", f"temperatura do {label}", f"temperatura da {label}", label]
        out.append(Var(tag, f"Temperatura {label}", "°C", "line", [_norm(w) for w in words]))
    out.append(Var("TempOilNow", "Temperatura Óleo", "°C", "line", _ALIASES["TempOilNow"]))
    for tag, meta in KPI_META.items():
        if meta["group"] in _LINE_GROUPS and tag != "ProductionCycle":
            out.append(Var(tag, meta["label"], meta["unit"], "line", [_norm(meta["label"])] + _ALIASES.get(tag, [])))
    if known:
        out = [v for v in out if v.kind == "bar" or v.key in known]
    return out


def resolve(names: list[str], cat: list[Var]) -> list[Var]:
    """Nomes pedidos -> variáveis. Aceita a chave, o rótulo ou um apelido; 'temperaturas' traz todas as zonas."""
    picked: list[Var] = []

    def add(v: Var):
        if v not in picked:
            picked.append(v)

    for raw in names:
        n = _norm(str(raw))
        if not n:
            continue
        if n in ("temperaturas", "temperatura", "canhao", "temperaturas do canhao", "zonas"):
            for v in cat:
                if v.unit == "°C" and v.key != "TempOilNow":
                    add(v)
            continue
        hit = next((v for v in cat if n == _norm(v.key) or n == _norm(v.label) or n in v.words), None)
        if hit is None:  # "ciclo de hoje" -> "ciclo"; o que sobra do pedido precisa ser só palavra de ligação
            toks = set(n.split())
            cands = [(len(w), v) for v in cat for w in v.words
                     if set(w.split()) <= toks and toks - set(w.split()) <= _FILLER]
            hit = max(cands, key=lambda c: c[0])[1] if cands else None
        if hit is None:
            raise ChartError(f"Não encontrei a variável \"{raw}\" nesta máquina.")
        add(hit)
    if not picked:
        raise ChartError("Diga qual variável mostrar.")
    if len(picked) > MAX_VARS:
        raise ChartError(f"No máximo {MAX_VARS} variáveis por gráfico.")
    if len({v.kind for v in picked}) > 1:
        raise ChartError("Peças e refugo (barras) e valores como ciclo ou temperatura (linha) vão em gráficos separados.")
    if len({v.unit for v in picked}) > MAX_UNITS:
        raise ChartError(f"No máximo {MAX_UNITS} unidades diferentes no mesmo gráfico.")
    return picked


def bucket_for(hours: float) -> int:
    return 600 if hours <= 3 else 3600 if hours <= 48 else 86400


def build(storage, store, machine_id: int, picked: list[Var], hours: float, compare: bool,
          now: float | None = None) -> dict:
    now = now or time.time()
    span = hours * 3600
    start = now - span
    since = start - span if compare else start
    kind = picked[0].kind
    bucket = bucket_for(hours)
    series = []
    for v in picked:
        if kind == "bar":
            # cada período é contado à parte: o intervalo cortado pelo início não vai inteiro para um só
            def count(a, b):
                return machine_buckets(storage, store, machine_id, a, b, bucket, bad=v.key == "refugo")
            cur = count(start, now)
            prev = [[b + span, val] for b, val in count(since, start)] if compare else []
        else:
            pts = storage.history([v.key], since, max_points=600 if compare else 300).get(v.key, [])
            cur = [[t, val] for t, val in pts if t >= start]
            prev = [[t + span, val] for t, val in pts if t < start]
        series.append({"key": v.key, "label": v.label, "unit": v.unit, "previous": False, "points": cur})
        if compare:
            series.append({"key": v.key, "label": f"{v.label} (período anterior)", "unit": v.unit,
                           "previous": True, "points": prev})
    return {"kind": kind, "hours": round(hours, 2), "start": start, "end": now,
            "bucket_seconds": bucket if kind == "bar" else None, "compare": compare, "series": series}


def summary(s: dict, kind: str) -> dict:
    vals = [v for _, v in s["points"] if v is not None]
    if not vals:
        return {"sem_dados": True}
    if kind == "bar":
        top = max(s["points"], key=lambda p: p[1])
        low = min(s["points"], key=lambda p: p[1])
        return {"total": round(sum(vals)), "maior": round(top[1]), "maior_em": top[0], "menor": round(low[1]), "menor_em": low[0]}
    return {"media": round(sum(vals) / len(vals), 2), "minimo": round(min(vals), 2), "maximo": round(max(vals), 2),
            "ultimo": round(vals[-1], 2)}
