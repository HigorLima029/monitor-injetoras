"""Histórico fictício para demonstrar os dashboards (modo demo).

- seed(): 8 h da máquina de bancada (formato antigo, usado nos testes).
- Frota do demo: 5 injetoras simuladas, cada uma com um comportamento diferente (a melhor, uma com
  muito refugo, uma com muitas paradas, uma lenta), com 7 dias de histórico, molde com ciclo padrão
  e uma ordem em andamento. Serve para comparar máquinas e para a Senhora Chen responder
  "qual rendeu mais / menos".

Uso:  python -m app.demo_seed  (usa DB_PATH do .env; não toca na máquina)
Depois rode o monitor com SIMULATE=1 para continuar o fluxo ao vivo.
"""
from __future__ import annotations

import json
import math
import os
import random
import secrets
import sys
import time

from .accounts import AccountStore
from dataclasses import dataclass, field
from pathlib import Path

from .config import settings
from .security import new_totp_secret, otpauth_uri, totp_code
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


# ---- frota do demo ------------------------------------------------------
@dataclass(frozen=True)
class DemoProfile:
    key: str
    name: str
    product: str
    mold_code: str
    cycle: float          # ciclo real médio (s)
    std_cycle: float      # ciclo padrão do molde (s): base do desempenho
    cavities: int
    scrap: float          # fração de refugo (por peça)
    stops_per_day: int    # paradas não planejadas por dia
    stop_minutes: tuple[float, float]  # duração de cada uma
    stop_reasons: tuple[str, ...] = ("falha", "ajuste", "falta_material")
    alarm_prob: float = 0.004          # simulação ao vivo
    alarm_secs: tuple[float, float] = (40, 120)
    seed: int = 1
    order_planned: int = 20000
    temps: dict = field(default_factory=dict)


# A primeira é a bancada (a máquina que o demo sempre teve); as outras mostram cenários típicos.
DEMO_FLEET: tuple[DemoProfile, ...] = (
    DemoProfile("bancada", "Injetora Chen Hsong (bancada)", "Copinho 200 ml", "9000001", 24.0, 22.0, 1,
                0.03, 4, (12, 30), seed=7, order_planned=2000),
    DemoProfile("jm228", "JM228 MK6 B&R", "Tampa rosca 28 mm", "MT-228", 19.3, 18.0, 4,
                0.01, 4, (15, 30), ("ajuste", "falha"), alarm_prob=0.002, seed=11, order_planned=60000),
    DemoProfile("speed208", "SPEED 208", "Pote 500 ml", "MT-208", 21.8, 21.0, 2,
                0.07, 3, (12, 25), ("qualidade", "ajuste"), seed=13, order_planned=30000),
    DemoProfile("spark168", "SPARK EH 168 Inovance", "Cabide infantil", "MT-168", 30.0, 28.0, 1,
                0.025, 8, (40, 90), ("falta_material", "falha", "troca_molde", "falta_operador"),
                alarm_prob=0.012, alarm_secs=(150, 420), seed=17, order_planned=8000),
    DemoProfile("jm458", "JM458 MK6 PRO", "Caixa organizadora", "MT-458", 42.0, 34.0, 8,
                0.015, 3, (12, 30), ("ajuste", "falha"), seed=19, order_planned=40000),
)
DEMO_BY_NAME = {p.name: p for p in DEMO_FLEET}
STOP_ALARMS = {"falha": "WarnCycleTooLong", "qualidade": "WarnProductDropNot",
               "falta_material": "WarnFrontSafetyDoorOpen"}


def profile_for(name: str) -> DemoProfile:
    return DEMO_BY_NAME.get(name, DEMO_FLEET[0])


def seed_profile(storage: Storage, p: DemoProfile, days: float = 7, now: float | None = None,
                 step_old: float = 60, step_recent: float = 30, recent_hours: float = 8) -> None:
    """Grava `days` dias de histórico do perfil: contador, refugo, ciclo, energia e paradas.

    As últimas `recent_hours` horas vão com mais detalhe (temperaturas, pressão), como na bancada;
    o resto só com o necessário para produção, OEE e comparações (deixa o banco leve).
    """
    rng = random.Random(p.seed)
    now = time.time() if now is None else now
    start = now - days * 86400
    # paradas não planejadas: espalhadas pelo dia, com motivo; + intervalo de almoço (planejada)
    stops: list[tuple[float, float, str]] = []
    day0 = start - (start % 86400)
    d = day0
    while d < now:
        for _ in range(p.stops_per_day):
            a = d + rng.uniform(1, 23) * 3600
            b = a + rng.uniform(*p.stop_minutes) * 60
            stops.append((a, b, rng.choice(p.stop_reasons)))
        lunch = d + 15 * 3600  # 12:00 em Brasília (UTC-3)
        stops.append((lunch, lunch + 3600, "intervalo"))
        d += 86400
    merged: list[tuple[float, float, str]] = []
    for a, b, r in sorted(stops):  # sem sobreposição: a seguinte só começa depois da anterior
        if merged and a < merged[-1][1] + 300:
            continue
        merged.append((a, b, r))
    stops = [(a, b, r) for a, b, r in merged if b > start and a < now - 60]

    count = float(rng.randint(20000, 90000))
    bad = round(count * p.cavities * p.scrap)
    batch: list[tuple[float, dict]] = []
    power = 3000.0 + rng.uniform(0, 2000)
    t = start
    while t < now - step_recent:
        recent = t >= now - recent_hours * 3600
        step = step_recent if recent else step_old
        stopped = next((s for s in stops if s[0] <= t < s[1]), None)
        cycle = p.cycle * (1 + 0.04 * math.sin(t / 2400) + rng.uniform(-0.03, 0.04))
        if not stopped:
            made = step / cycle
            count += made
            bad += made * p.cavities * p.scrap * (0.6 + 0.8 * rng.random())  # refugo é por peça
            power += 0.08 * step / 30
        vals: dict[str, float | None] = {
            "ProductionCount": float(int(count)), "BadProduction": float(int(bad)),
            "ProductionGoodCount": float(int(count) - int(bad)), "DefectCount": float(int(bad)),
            "CycleMonitor": None if stopped else round(cycle, 2),
            "PowerConsume": round(power, 2),
        }
        if recent:
            vals.update({"InjectMaxPress": round(96 + rng.uniform(-3, 3), 1),
                         "InjectEndLastPos": round(6.2 + 0.25 * math.sin(t / 900) + rng.uniform(-0.1, 0.1), 2)})
            for sp_tag, sp in SETPOINTS.items():
                now_tag = "TempOilNow" if sp_tag == "TempOil" else sp_tag + "Now"
                vals[sp_tag] = sp
                vals[now_tag] = round(sp + 1.8 * math.sin(t / 700 + len(sp_tag)) + rng.uniform(-0.5, 0.5), 1)
                if sp_tag != "TempOil":
                    vals["Min" + sp_tag] = 20.0
                    vals["Max" + sp_tag] = 20.0
        batch.append((t, vals))
        t += step
    storage.add_samples_many(batch)
    labels = {"falha": "Ciclo muito longo", "qualidade": "Peça não caiu",
              "falta_material": "Falta de material no funil"}
    for a, b, reason in stops:
        tag = STOP_ALARMS.get(reason)
        if tag:
            storage.open_alarm(tag, a)
            storage.close_alarm(tag, b)
        storage.start_stop(a, reason, labels.get(reason, ""), ended=b)
    # ajustes de parâmetros feitos no painel (antes -> depois): um punhado por dia, dentro do período
    ajustes = [("BackPress", 8.0, 10.0), ("TempZ3", 245.0, 250.0), ("Hold1Pres", 60.0, 65.0), ("CoolTime", 12.0, 10.5)]
    for d in range(int(days) + 1):
        ts = now - d * 86400 - rng.uniform(1, 20) * 3600
        if start < ts < now - 60:
            tag, old, new = ajustes[d % len(ajustes)]
            storage.add_param_changes(ts, [(tag, old, new) if d % 2 == 0 else (tag, new, old)])


def seed_machine_extras(store, machine_id: int, p: DemoProfile, now: float | None = None) -> None:
    """Molde (com ciclo padrão) montado há 8 dias e uma ordem em andamento."""
    from .molds import Mold
    from .orders import Order
    now = time.time() if now is None else now
    mold = store.add_mold(Mold(None, p.mold_code, p.product, p.cavities, std_cycle=p.std_cycle))
    store.mount_mold(machine_id, mold.id, now=now - 8 * 86400)
    o = store.add_order(Order(None, f"OP-{p.key.upper()}-01", p.product, p.order_planned, machine_id,
                              mold_id=mold.id), now=now - 2 * 86400)
    store.start_order(o.id, now=now - 2 * 86400)
    store.add_order_pieces(machine_id, int(p.order_planned * (0.35 + 0.4 * random.Random(p.seed).random())))


def seed_fleet(store, machines_dir: str, first_id: int | None = None, days: float = 7) -> list[int]:
    """Frota do demo. `first_id` = máquina de bancada já criada (recebe o perfil 'bancada')."""
    from .machines import Machine
    mdir = Path(machines_dir)
    mdir.mkdir(parents=True, exist_ok=True)
    ids: list[int] = []
    now = time.time()
    for i, p in enumerate(DEMO_FLEET):
        if i == 0 and first_id is not None:
            mid = first_id
        else:
            m = store.add(Machine(None, p.name, "demo", f"127.0.0.{10 + i}", notes="Máquina simulada do demo"))
            mid = m.id
        db = mdir / f"{mid}.db"
        db.unlink(missing_ok=True)  # o histórico do perfil substitui o de 8 h antigo
        st = Storage(str(db))
        try:
            seed_profile(st, p, days=days, now=now)
        finally:
            st.close()
        seed_machine_extras(store, mid, p, now=now)
        ids.append(mid)
    return ids


def _saved_access(path: Path) -> tuple[str, str] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        password, secret = d["senha"], d["segredo"]
        totp_code(secret, 0)  # segredo estragado: gera outro acesso
        return (password, secret) if len(password) >= 12 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_access(path: Path, password: str, secret: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # só o dono lê
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"senha": password, "segredo": secret}, f)


def seed_demo_account(store: AccountStore, access_file: Path | None = None) -> tuple[str, str] | None:
    """Conta mãe "demo" com senha e 2º fator aleatórios (só no modo demo, banco próprio).

    Com `access_file`, o acesso fica guardado nele e é o mesmo nas próximas subidas (a demo
    recria o banco toda vez); para trocar, basta apagar o arquivo.

    Devolve (senha, segredo) para o terminal mostrar; None se já existe uma conta mãe."""
    if any(u.role == "mae" for u in store.list_users()):
        return None
    saved = _saved_access(access_file) if access_file else None
    password, secret = saved or (secrets.token_urlsafe(12), new_totp_secret())  # senha: ~16 caracteres
    if access_file and not saved:
        _save_access(access_file, password, secret)
    store.add_user("demo", "Demonstração", "mae", password, totp_secret=secret)
    return password, secret


def _print_demo_account(store: AccountStore) -> None:
    access = Path(settings.config_db_path).with_name("demo_acesso.json")
    got = seed_demo_account(store, access)
    if got is None:
        return
    password, secret = got
    print("\n=== Acesso da demonstração (só vale para esta demo) ===")
    print("Usuário: demo")
    print(f"Senha:   {password}")
    print(f"2º fator: cadastre no app autenticador o segredo {secret}")
    print(f"          ou o endereço {otpauth_uri(secret, 'demo')}")
    print("O acesso é o mesmo nas próximas vezes: no autenticador, cadastre uma vez só.")
    print(f"Para trocar, apague {access}")
    print("======================================================\n")


if __name__ == "__main__":
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 8
    s = Storage(settings.db_path)
    seed(s, hours)
    s.close()
    print(f"histórico de demonstração gravado em {settings.db_path}")
    acc = AccountStore(settings.config_db_path)
    try:
        _print_demo_account(acc)
    finally:
        acc.close()
