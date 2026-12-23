"""Comparação entre máquinas: produção, refugo, OEE, paradas e ciclo de cada uma no mesmo período.

Usada pela tela "Comparar máquinas" e pela Senhora Chen ("qual máquina rendeu mais?").
Cada máquina é lida do próprio histórico (data/machines/<id>.db). Hoje o Monitor só coleta a
máquina aberta (e, no demo, as simuladas): as outras podem ter lacunas no período, por isso cada
linha traz a cobertura (quanto do período tem leitura) e um aviso quando ela é baixa.

Somente leitura.
"""
from __future__ import annotations

import time
from datetime import datetime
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


def production_timeline(mgr, period: str, machines, pieces_per_bucket, now: float | None = None) -> dict:
    """Peças da fábrica ao longo do período, por máquina (para o gráfico empilhado do Comparar).
    Hoje e 24 h: por hora. 7 e 30 dias: por dia, começando à meia-noite local."""
    now = time.time() if now is None else now
    start, end, label = window(period, now)
    daily = period in ("7d", "30d")
    mdir = Path(getattr(mgr.settings, "machines_dir", "data/machines"))
    totals: dict[int, float] = {}
    buckets: dict[float, dict[str, float]] = {}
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
            pts = pieces_per_bucket(storage, start - 3600, 3600)
        finally:
            if opened is not None:
                opened.close()
        names[m.id] = m.name
        for b, v in pts:
            if b + 3600 <= start or not v:
                continue  # a hora que termina antes do início fica de fora
            key = b
            if daily:
                key = datetime.fromtimestamp(max(b, start)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            row = buckets.setdefault(key, {})
            row[str(m.id)] = row.get(str(m.id), 0) + v
            totals[m.id] = totals.get(m.id, 0) + v
    order = sorted(names, key=lambda i: (-totals.get(i, 0), names[i]))
    return {
        "period": period, "label": label, "start": start, "end": end, "bucket": "dia" if daily else "hora",
        "machines": [{"id": i, "name": names[i], "pieces": round(totals.get(i, 0))} for i in order],
        "buckets": [{"t": t, "pieces": {k: round(v) for k, v in buckets[t].items()}} for t in sorted(buckets)],
    }
