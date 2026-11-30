"""OEE = Disponibilidade x Desempenho x Qualidade, num intervalo de tempo.

- Tempo considerado: só o tempo em que o Monitor estava lendo a máquina (lacunas sem leitura
  ficam fora, para não contar como "produzindo" um período sem informação).
- Disponibilidade = tempo produzindo / tempo planejado. Paradas com motivo marcado como
  "planejada" (intervalo, preventiva, máquina desligada) saem do tempo planejado; "Sem
  comunicação" também sai (não se sabe o que a máquina fez).
- Desempenho = tempo ideal / tempo produzindo, com tempo ideal = ciclos x ciclo padrão do molde
  montado em cada trecho. Sem ciclo padrão cadastrado, não há desempenho (nem OEE).
- Qualidade = (peças - refugo) / peças, com o refugo que o painel informa (BadProduction).
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

GAP_SECONDS = 300  # leituras separadas por mais que isso = Monitor não estava lendo
COUNT_TAG = "ProductionCount"
BAD_TAG = "BadProduction"
PIECE_TAG = "PieceCount"
NO_COMM = "sem_comunicacao"

_SHIFT = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_shifts(text: str) -> list[tuple[int, int]]:
    """'06:00-14:00, 14:00-22:00, 22:00-06:00' -> [(360, 840), ...] em minutos do dia."""
    out = []
    for part in (text or "").replace(";", ",").split(","):
        if not part.strip():
            continue
        m = _SHIFT.match(part)
        if not m:
            raise ValueError(f"turno inválido: {part.strip()!r} (use HH:MM-HH:MM)")
        h1, m1, h2, m2 = map(int, m.groups())
        if h1 > 23 or h2 > 24 or m1 > 59 or m2 > 59:
            raise ValueError(f"horário inválido no turno {part.strip()!r}")
        a, b = h1 * 60 + m1, h2 * 60 + m2
        if a == b:
            raise ValueError(f"turno sem duração: {part.strip()!r}")
        out.append((a, b))
    return out


def current_shift(shifts: list[tuple[int, int]], now: float) -> tuple[float, float, str] | None:
    """Início, fim e rótulo do turno que contém 'now' (turno pode virar a meia-noite)."""
    t = datetime.fromtimestamp(now)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in (midnight, midnight - timedelta(days=1)):
        for a, b in shifts:
            start = day + timedelta(minutes=a)
            end = day + timedelta(minutes=b if b > a else b + 1440)
            if start <= t < end:
                return start.timestamp(), end.timestamp(), f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}"
    return None


def _overlap(a: float, b: float, s: float, e: float) -> float:
    return max(0.0, min(b, e) - max(a, s))


def _series(storage, tag: str, start: float, end: float) -> list[tuple[float, float]]:
    with storage._lock:
        prev = storage._conn.execute(
            "SELECT ts, value FROM samples WHERE tag=? AND ts<? AND value IS NOT NULL ORDER BY ts DESC LIMIT 1",
            (tag, start),
        ).fetchone()
        rows = storage._conn.execute(
            "SELECT ts, value FROM samples WHERE tag=? AND ts>=? AND ts<=? AND value IS NOT NULL ORDER BY ts",
            (tag, start, end),
        ).fetchall()
    return ([prev] if prev else []) + rows


def increase(storage, tag: str, start: float, end: float, raw: bool = False) -> float:
    """Quanto o contador subiu dentro do intervalo (mesmas regras do histórico)."""
    total, prev = 0.0, None
    for ts, v in _series(storage, tag, start, end):
        if prev is not None and ts >= start:
            d = v - prev
            if d > 0 and (raw or (d <= storage.MAX_STEP and prev != 0)):
                total += d
        prev = v
    return total


def monitored_spans(storage, start: float, end: float) -> list[tuple[float, float]]:
    """Trechos do intervalo cobertos por leituras (lacunas maiores que GAP_SECONDS ficam fora)."""
    pts = [ts for ts, _ in _series(storage, COUNT_TAG, start, end)]
    spans: list[tuple[float, float]] = []
    for a, b in zip(pts, pts[1:]):
        if b - a <= GAP_SECONDS:
            a, b = max(a, start), min(b, end)
            if b > a:
                if spans and spans[-1][1] >= a:
                    spans[-1] = (spans[-1][0], b)
                else:
                    spans.append((a, b))
    return spans


def monitored_time(storage, start: float, end: float) -> float:
    return sum(b - a for a, b in monitored_spans(storage, start, end))


def compute(storage, store, machine_id: int, start: float, end: float, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    end = min(end, now)
    planned_codes = store.planned_reason_codes()
    warnings: list[str] = []

    spans = monitored_spans(storage, start, end)
    monitored = sum(b - a for a, b in spans)
    planned_stop = unplanned_stop = no_comm = 0.0
    for s in storage.stops(start):
        # só a parte da parada que caiu em trecho com leitura (lacuna já está fora)
        ov = sum(_overlap(s["started"], s["ended"] or now, a, b) for a, b in spans)
        if not ov:
            continue
        if s["reason"] == NO_COMM:
            no_comm += ov
        elif s["reason"] in planned_codes:
            planned_stop += ov
        else:
            unplanned_stop += ov  # sem motivo também conta contra (é perda até alguém dizer o contrário)
    planned_time = max(0.0, monitored - planned_stop - no_comm)
    run_time = max(0.0, planned_time - unplanned_stop)
    availability = run_time / planned_time if planned_time > 0 else None

    # desempenho: ciclos de cada trecho de molde x ciclo padrão daquele molde
    cycles = ideal = pieces = 0.0
    missing_std = 0.0
    mounts = store.mold_history(machine_id, limit=500)
    covered = []
    for m in mounts:
        a, b = max(m["mounted_at"], start), min(m["removed_at"] or end, end)
        if b <= a:
            continue
        c = increase(storage, COUNT_TAG, a, b)
        cycles += c
        pieces += c * max(1, int(m["active_cavities"] or 1))  # peças = ciclos x cavidades daquele molde
        covered.append((a, b))
        if m.get("std_cycle"):
            ideal += c * m["std_cycle"]
        else:
            missing_std += c
    # trechos sem molde montado
    t = start
    for a, b in sorted(covered) + [(end, end)]:
        if a > t:
            c = increase(storage, COUNT_TAG, t, a)
            cycles += c
            pieces += c  # sem molde: 1 peça por ciclo
            missing_std += c
        t = max(t, b)
    performance = None
    if cycles and missing_std == 0 and run_time > 0:
        performance = ideal / run_time
    elif cycles and missing_std:
        warnings.append("Sem ciclo padrão no molde (ou máquina sem molde): cadastre o ciclo padrão para ter o desempenho e o OEE.")

    has_bad = storage.first_value_since(BAD_TAG, start - 3600) is not None
    bad = increase(storage, BAD_TAG, start, end) if has_bad else 0.0
    quality = None
    if pieces > 0:
        quality = max(0.0, (pieces - bad) / pieces)
        if not has_bad:
            warnings.append("O painel não informa refugo: qualidade considerada 100%.")
    if no_comm:
        warnings.append("Houve tempo sem comunicação: ficou fora do cálculo.")
    if performance is not None and performance > 1.1:
        warnings.append("Desempenho acima de 110%: o ciclo padrão do molde parece maior que o ciclo real.")

    oee = None
    if availability is not None and performance is not None and quality is not None:
        oee = availability * min(performance, 1.0) * quality

    r = lambda x: None if x is None else round(x, 4)
    return {
        "start": start, "end": end,
        "availability": r(availability), "performance": r(performance), "quality": r(quality), "oee": r(oee),
        "monitored_seconds": round(monitored), "planned_seconds": round(planned_time),
        "planned_stop_seconds": round(planned_stop), "unplanned_stop_seconds": round(unplanned_stop),
        "no_comm_seconds": round(no_comm), "run_seconds": round(run_time),
        "cycles": round(cycles), "ideal_seconds": round(ideal), "pieces": round(pieces), "bad": round(bad),
        "warnings": warnings,
    }
