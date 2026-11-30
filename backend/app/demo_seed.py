"""Preenche o banco com 8 h de histórico fictício, para demonstrar os dashboards.

Uso:  python -m app.demo_seed  (usa DB_PATH do .env; não toca na máquina)
Depois rode o monitor com SIMULATE=1 para continuar o fluxo ao vivo.
"""
from __future__ import annotations

import math
import random
import sys
import time

from .config import settings
from .storage import Storage
from .tags import alarm_label

SETPOINTS = {"TempNozzle": 99.0, "TempZ1": 270.0, "TempZ2": 260.0, "TempZ3": 250.0,
             "TempZ4": 200.0, "TempZ5": 200.0, "TempOil": 45.0}


def seed(storage: Storage, hours: float = 8, step: float = 30, seed_value: int = 7) -> None:
    rng = random.Random(seed_value)
    now = time.time()
    start = now - hours * 3600
    count, bad, power = 1000.0, 12.0, 3800.0
    stop_windows = [(start + 2.1 * 3600, start + 2.5 * 3600, "WarnFrontSafetyDoorOpen"),
                    (start + 5.3 * 3600, start + 5.45 * 3600, "WarnProductDropNot"),
                    (start + 6.6 * 3600, start + 6.7 * 3600, "WarnCycleTooLong")]
    t = start
    while t < now - step:
        stopped = next((w for w in stop_windows if w[0] <= t < w[1]), None)
        cycle = 24 + 1.5 * math.sin(t / 2400) + rng.uniform(-0.6, 0.9)
        if not stopped:
            made = step / cycle
            count += made
            bad += made * (0.02 + 0.02 * rng.random())
            power += 0.08
        vals = {
            "ProductionCount": float(int(count)), "BadProduction": float(int(bad)),
            "ProductionGoodCount": float(int(count) - int(bad)), "DefectCount": float(int(bad)),
            "CycleMonitor": None if stopped else round(cycle, 2),
            "InjectMaxPress": round(96 + rng.uniform(-3, 3), 1),
            "InjectEndLastPos": round(6.2 + 0.25 * math.sin(t / 900) + rng.uniform(-0.1, 0.1), 2),
            "PowerConsume": round(power, 2), "TargetProductionCount": 2000.0,
        }
        for sp_tag, sp in SETPOINTS.items():
            now_tag = "TempOilNow" if sp_tag == "TempOil" else sp_tag + "Now"
            drift = 4 if (stopped and sp_tag == "TempZ3") else 0
            vals[sp_tag] = sp
            vals[now_tag] = round(sp - drift + 1.8 * math.sin(t / 700 + len(sp_tag)) + rng.uniform(-0.5, 0.5), 1)
            if sp_tag != "TempOil":
                vals["Min" + sp_tag] = 20.0
                vals["Max" + sp_tag] = 20.0
        storage.add_samples(t, vals)
        t += step
    for i, (a, b, tag) in enumerate(stop_windows):
        storage.open_alarm(tag, a)
        storage.close_alarm(tag, b)
        # paradas da demonstração: duas com o motivo sugerido pelo alarme e uma sem motivo
        if i < 2:
            storage.start_stop(a, "falha", alarm_label(tag), ended=b)
        else:
            storage.start_stop(a, ended=b)
    # ajustes de parâmetros da demonstração (antes -> depois)
    storage.add_param_changes(start + 2.5 * 3600 + 120, [("BackPress", 8.0, 10.0)])
    storage.add_param_changes(start + 5.5 * 3600, [("TempZ3", 245.0, 250.0), ("Hold1Pres", 60.0, 65.0)])
    storage.add_param_changes(start + 6.8 * 3600, [("CoolTime", 12.0, 10.5)])


def seed_orders(store, machine_id: int) -> None:
    """Ordens de exemplo da demonstração: uma em andamento e duas na fila."""
    from .molds import Mold
    from .orders import Order
    now = time.time()
    # molde de 1 cavidade com ciclo padrão de 22 s (o simulado faz ~24 s): dá OEE na demo
    mold = store.add_mold(Mold(None, "9000001", "Copinho 200 ml", 1, std_cycle=22.0))
    store.mount_mold(machine_id, mold.id, now=now - 9 * 3600)
    a = store.add_order(Order(None, "OP-2026-0151", "Copinho 200 ml", 2000, machine_id, mold_id=mold.id),
                        now=now - 7200)
    store.start_order(a.id, now=now - 7200)
    store.add_order_pieces(machine_id, 1340)
    store.add_order(Order(None, "OP-2026-0152", "Tampa rosca 28 mm", 5000, machine_id, due=now + 2 * 86400))
    store.add_order(Order(None, "OP-2026-0153", "Copinho 200 ml", 1500, machine_id))


if __name__ == "__main__":
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 8
    s = Storage(settings.db_path)
    seed(s, hours)
    s.close()
    print(f"histórico de demonstração gravado em {settings.db_path}")
