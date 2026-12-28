"""Comparação entre máquinas: produção, refugo, OEE, paradas e ciclo de cada uma no mesmo período.

Usada pela tela "Comparar máquinas" e pela Senhora Chen ("qual máquina rendeu mais?").
Cada máquina é lida do próprio histórico (data/machines/<id>.db). Hoje o Monitor só coleta a
máquina aberta (e, no demo, as simuladas): as outras podem ter lacunas no período, por isso cada
linha traz a cobertura (quanto do período tem leitura) e um aviso quando ela é baixa.

Somente leitura.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

from . import oee as oee_calc
from .storage import Storage

PERIODS = {"hoje": "Hoje", "24h": "Últimas 24 h", "7d": "Últimos 7 dias", "30d": "Últimos 30 dias"}
LOW_COVERAGE = 0.8  # abaixo disso a comparação daquela máquina vem com aviso


def window(period: str, now: float) -> tuple[float, float, str]:
    if period not in PERIODS:
        raise ValueError("período inválido (use hoje, 24h, 7d ou 30d)")
    if period == "hoje":
        start = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    else:
        start = now - {"24h": 1, "7d": 7, "30d": 30}[period] * 86400
    return start, now, PERIODS[period]


def _machine_row(storage, store, m, start: float, end: float, now: float, reason_labels: dict,
                 client: str = "") -> dict:
    r = oee_calc.compute(storage, store, m.id, start, end, now)
    span = max(1.0, end - start)
    coverage = r["monitored_seconds"] / span
    # paradas: quantidade e o motivo que mais tirou tempo (sem contar as planejadas)
    planned = store.planned_reason_codes()
    by_reason: dict[str, float] = {}
    n_stops = 0
    for s in storage.stops(start):
        if s["reason"] in planned or s["reason"] == oee_calc.NO_COMM:
            continue
        a, b = max(s["started"], start), min(s["ended"] or now, end)
        if b <= a:
            continue
        n_stops += 1
        key = s["reason"] or "sem_motivo"
        by_reason[key] = by_reason.get(key, 0.0) + (b - a)
    top = max(by_reason.items(), key=lambda kv: kv[1]) if by_reason else None
    mount = store.mounted_mold(m.id) or {}
    avg_cycle = (r["run_seconds"] / r["cycles"]) if r["cycles"] else None
    warnings = list(r["warnings"])
    if coverage < LOW_COVERAGE:
        warnings.insert(0, f"Só {round(coverage * 100)}% do período tem leitura desta máquina: "
                           "compare com cuidado.")
    pieces, bad = r["pieces"], r["bad"]
    return {
        "id": m.id, "name": m.name, "kind": m.kind, "client": client,
        "pieces": pieces, "bad": bad, "good": max(0, pieces - bad),
        "scrap_pct": round(100 * bad / pieces, 2) if pieces else None,
        "oee": r["oee"], "availability": r["availability"], "performance": r["performance"],
        "quality": r["quality"],
        "run_seconds": r["run_seconds"], "unplanned_stop_seconds": r["unplanned_stop_seconds"],
        "planned_stop_seconds": r["planned_stop_seconds"], "cycles": r["cycles"],
        "stops": n_stops,
        "top_stop": None if top is None else {
            "reason": reason_labels.get(top[0], "Sem motivo" if top[0] == "sem_motivo" else top[0]),
            "seconds": round(top[1])},
        "avg_cycle": round(avg_cycle, 2) if avg_cycle else None,
        "std_cycle": mount.get("std_cycle"), "mold": mount.get("mold_name") or mount.get("mold_code"),
        "pieces_per_hour": round(pieces / (r["run_seconds"] / 3600)) if r["run_seconds"] else None,
        "coverage": round(coverage, 3), "warnings": warnings,
    }


def compare(mgr, period: str = "7d", now: float | None = None, machines=None, client_of=None) -> dict:
    """Uma linha por máquina, no mesmo período. `machines`: só estas (as que o usuário vê);
    None = todas as cadastradas."""
    now = time.time() if now is None else now
    start, end, label = window(period, now)
    store = mgr.store
    reason_labels = {r["code"]: r["label"] for r in store.list_reasons()}
    mdir = Path(getattr(mgr.settings, "machines_dir", "data/machines"))
    rows, missing = [], []
    for m in (store.list() if machines is None else machines):
        storage = mgr.storage_of(m.id)
        opened = None
        if storage is None:
            path = mdir / f"{m.id}.db"
            if not path.exists():
                missing.append(m.name)
                continue
            storage = opened = Storage(str(path))
        try:
            rows.append(_machine_row(storage, store, m, start, end, now, reason_labels,
                                     client_of(m) if client_of else ""))
        finally:
            if opened is not None:
                opened.close()
    return {"period": period, "label": label, "start": start, "end": end, "machines": rows,
            "without_history": missing}


def ranking_summary(data: dict) -> dict:
    """Versão curta para a IA: ranking por OEE e por peças, com os números que explicam."""
    def pct(x):
        return None if x is None else round(100 * x, 1)

    rows = data["machines"]
    by_oee = sorted([r for r in rows if r["oee"] is not None], key=lambda r: r["oee"], reverse=True)
    by_pieces = sorted(rows, key=lambda r: r["pieces"], reverse=True)
    brief = [{
        "maquina": r["name"], "pecas": r["pieces"], "pecas_boas": r["good"], "refugo_pct": r["scrap_pct"],
        "oee_pct": pct(r["oee"]), "disponibilidade_pct": pct(r["availability"]),
        "desempenho_pct": pct(r["performance"]), "qualidade_pct": pct(r["quality"]),
        "horas_produzindo": round(r["run_seconds"] / 3600, 1),
        "horas_paradas_nao_planejadas": round(r["unplanned_stop_seconds"] / 3600, 1),
        "paradas": r["stops"], "maior_motivo_de_parada": r["top_stop"],
        "ciclo_medio_s": r["avg_cycle"], "ciclo_padrao_s": r["std_cycle"],
        "pecas_por_hora": r["pieces_per_hour"], "cobertura_pct": round(100 * r["coverage"]),
        "avisos": r["warnings"][:2],
    } for r in by_pieces]
    return {
        "periodo": data["label"],
        "ranking_oee": [r["name"] for r in by_oee],
        "ranking_pecas": [r["name"] for r in by_pieces],
        "maquinas": brief,
        "sem_historico": data["without_history"],
    }


def _count_by_step(storage, tag: str, segs, start: float, end: float, step: float) -> dict[float, float]:
    """Quanto o contador subiu em cada intervalo de `step` s, só dentro de [start, end]. `segs` =
    (início, fim, multiplicador). Intervalo cortado pelo começo ou fim conta só o pedaço de dentro."""
    whole = {b: v for b, v in storage.increments(tag, start, step)}
    out: dict[float, float] = {}
    h = start // step * step
    while h < end:
        a, b = max(h, start), min(h + step, end)
        parts = [(max(a, s0), min(b, s1), mult) for s0, s1, mult in segs if s0 < b and s1 > a]
        if a == h and b == h + step and len(parts) == 1:
            v = whole.get(h, 0.0) * parts[0][2]  # intervalo inteiro com um molde só: conta rápida
        else:  # cortado (início/fim do período ou troca de molde): conta exata de cada pedaço
            v = sum(oee_calc.increase(storage, tag, x, y) * mult for x, y, mult in parts)
        if v:
            out[h] = v
        h += step
    return out


def _pieces_by_hour(storage, store, machine_id: int, start: float, end: float, step: float = 3600) -> dict[float, float]:
    """Peças por hora com a mesma conta do OEE (ciclos x cavidades do molde montado em cada
    trecho; sem molde, 1 por ciclo), para o gráfico bater com o total do Comparar."""
    segs = []  # (início, fim, cavidades) cobrindo [start, end]
    for m in store.mold_history(machine_id, limit=500):
        a, b = max(m["mounted_at"], start), min(m["removed_at"] or end, end)
        if b > a:
            segs.append((a, b, max(1, int(m["active_cavities"] or 1))))
    segs.sort()
    full, t = [], start
    for a, b, cav in segs + [(end, end, 1)]:
        if a > t:
            full.append((t, a, 1))
        if b > a:
            full.append((a, b, cav))
        t = max(t, b)
    return _count_by_step(storage, oee_calc.COUNT_TAG, full, start, end, step)


def machine_buckets(storage, store, machine_id: int, start: float, end: float, bucket: float,
                    bad: bool = False) -> list[list[float]]:
    """[início, peças] (ou peças ruins) de uma máquina, só o que caiu em [start, end). `bucket` de
    1 dia = dia daqui, da meia-noite à meia-noite (não o dia UTC). Intervalo com leitura e sem
    peças vem com 0; sem leitura nenhuma, não vem."""
    daily = bucket >= 86400
    step = 3600 if daily else bucket
    tag = "BadProduction" if bad else oee_calc.COUNT_TAG
    vals = (_count_by_step(storage, tag, [(start, end, 1)], start, end, step) if bad
            else _pieces_by_hour(storage, store, machine_id, start, end, step))
    read = {b for b, _ in storage.increments(tag, start, step) if b < end}
    out: dict[float, float] = {}
    for h in sorted(read | set(vals)):
        k = h
        if daily:
            k = datetime.fromtimestamp(max(h, start)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        out[k] = out.get(k, 0) + vals.get(h, 0)
    return [[k, v] for k, v in sorted(out.items())]


def production_timeline(mgr, period: str, machines, now: float | None = None) -> dict:
    """Peças da fábrica ao longo do período, por máquina (para o gráfico empilhado do Comparar).
    Hoje e 24 h: por hora. 7 e 30 dias: por dia, começando à meia-noite local. Os intervalos sem
    peças também vêm (vazios), para o eixo do tempo ficar contínuo."""
    now = time.time() if now is None else now
    start, end, label = window(period, now)
    daily = period in ("7d", "30d")

    def key_of(ts: float) -> float:
        if daily:
            return datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return ts // 3600 * 3600

    buckets: dict[float, dict[str, float]] = {}
    k = key_of(start)
    while k < end:
        buckets[k] = {}
        k = (datetime.fromtimestamp(k) + timedelta(days=1)).replace(hour=0).timestamp() if daily else k + 3600
    mdir = Path(getattr(mgr.settings, "machines_dir", "data/machines"))
    totals: dict[int, float] = {}
    names: dict[int, str] = {}
    for m in machines:
        storage = mgr.storage_of(m.id)
        opened = None
        if storage is None:
            path = mdir / f"{m.id}.db"
            if not path.exists():
                continue
            storage = opened = Storage(str(path))
        try:
            per_hour = _pieces_by_hour(storage, mgr.store, m.id, start, end)
        finally:
            if opened is not None:
                opened.close()
        names[m.id] = m.name
        for h, v in per_hour.items():
            row = buckets.setdefault(key_of(max(h, start)), {})
            row[str(m.id)] = row.get(str(m.id), 0) + v
            totals[m.id] = totals.get(m.id, 0) + v
    order = sorted(names, key=lambda i: (-totals.get(i, 0), names[i]))
    return {
        "period": period, "label": label, "start": start, "end": end, "bucket": "dia" if daily else "hora",
        "machines": [{"id": i, "name": names[i], "pieces": round(totals.get(i, 0))} for i in order],
        "buckets": [{"t": t, "pieces": {k: round(v) for k, v in buckets[t].items()}} for t in sorted(buckets)],
    }


def stops_by_reason(mgr, period: str, machines, now: float | None = None) -> dict:
    """Tempo parado da fábrica por motivo, somando as máquinas (com quanto cada uma contribuiu).
    "Sem comunicação" fica de fora do gráfico (é a máquina desligada da rede, não parada de
    produção) e vem só como total à parte."""
    now = time.time() if now is None else now
    start, end, label = window(period, now)
    store = mgr.store
    labels = store.reason_labels()
    planned = store.planned_reason_codes()
    mdir = Path(getattr(mgr.settings, "machines_dir", "data/machines"))
    agg: dict[str, dict] = {}
    names: dict[int, str] = {}
    no_comm = 0.0
    for m in machines:
        storage = mgr.storage_of(m.id)
        opened = None
        if storage is None:
            path = mdir / f"{m.id}.db"
            if not path.exists():
                continue
            storage = opened = Storage(str(path))
        try:
            stops = storage.stops(start)
        finally:
            if opened is not None:
                opened.close()
        names[m.id] = m.name
        for s in stops:
            dur = max(0.0, min(s["ended"] or now, end) - max(s["started"], start))
            if dur <= 0:
                continue
            code = s["reason"] or ""
            if code == oee_calc.NO_COMM:
                no_comm += dur
                continue
            r = agg.setdefault(code, {"code": code, "label": labels.get(code, code) if code else "Sem motivo",
                                      "planned": code in planned, "seconds": 0.0, "count": 0, "by_machine": {}})
            r["seconds"] += dur
            r["count"] += 1
            r["by_machine"][str(m.id)] = r["by_machine"].get(str(m.id), 0.0) + dur
    reasons = sorted(agg.values(), key=lambda r: -r["seconds"])
    total_by_machine: dict[int, float] = {}
    for r in reasons:
        for k, v in r["by_machine"].items():
            total_by_machine[int(k)] = total_by_machine.get(int(k), 0) + v
    order = sorted(names, key=lambda i: (-total_by_machine.get(i, 0), names[i]))
    return {
        "period": period, "label": label, "start": start, "end": end,
        "machines": [{"id": i, "name": names[i], "minutes": round(total_by_machine.get(i, 0) / 60, 1)} for i in order],
        "reasons": [{"code": r["code"], "label": r["label"], "planned": r["planned"], "count": r["count"],
                     "minutes": round(r["seconds"] / 60, 1),
                     "by_machine": {k: round(v / 60, 1) for k, v in r["by_machine"].items()}} for r in reasons],
        "no_comm_minutes": round(no_comm / 60, 1),
    }
