"""Periféricos vinculados a uma máquina (ex.: alimentador Shini SAL-810G).

O periférico é lido junto com a máquina aberta, por um servidor OPC-UA próprio. Para o Shini é o
programa shini_gw no gateway CHL3200 (repo HigorLima029/shini-gateway), que lê o Shini pela RS485
e publica os dados no namespace "urn:chenhsong:shini".

IMPORTANTE: somente leitura. Este módulo nunca escreve nós OPC-UA nem manda comando ao periférico
(no Shini, o registrador 15 é liga/desliga: nunca).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from asyncua import Client, ua

log = logging.getLogger("periferico")

SHINI = "shini_sal810g"
KINDS = {SHINI: "Alimentador Shini SAL-810G"}
SHINI_NAMESPACE = "urn:chenhsong:shini"
DEFAULT_PORT = {SHINI: 4841}

PERIPHERAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS peripherals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_peripherals_machine ON peripherals(machine_id);
"""

# Eventos do periférico no histórico da máquina (início e fim)
EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS peripheral_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    peripheral_id INTEGER NOT NULL,
    peripheral_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    started REAL NOT NULL,
    ended REAL
);
CREATE INDEX IF NOT EXISTS ix_peri_events_started ON peripheral_events(started);
"""

EVENT_LABELS = {
    "falta_material": "Falta de material",
    "filtro_entupido": "Filtro entupido",
    "sem_comunicacao": "Sem comunicação",
}


# ---- cadastro -------------------------------------------------------------
@dataclass
class Peripheral:
    id: int | None
    machine_id: int
    kind: str
    name: str
    host: str
    port: int = 4841
    enabled: bool = True
    notes: str = ""

    @property
    def url(self) -> str:
        return f"opc.tcp://{self.host}:{self.port}"

    def public(self) -> dict:
        d = asdict(self)
        d["kind_label"] = KINDS.get(self.kind, self.kind)
        d["url"] = self.url
        return d


_FIELDS = ("machine_id", "kind", "name", "host", "port", "enabled", "notes")


def _validate(p: Peripheral) -> Peripheral:
    p.name = (p.name or "").strip()
    p.host = (p.host or "").strip()
    p.notes = (p.notes or "").strip()
    if p.kind not in KINDS:
        raise ValueError(f"tipo de periférico desconhecido: {p.kind!r}")
    if not p.name:
        raise ValueError("nome do periférico vazio")
    if not p.host:
        raise ValueError("IP do periférico vazio")
    if isinstance(p.port, bool) or not isinstance(p.port, int) or not 1 <= p.port <= 65535:
        raise ValueError(f"porta inválida: {p.port!r}")
    p.enabled = bool(p.enabled)
    return p


def _row(r) -> Peripheral:
    d = dict(zip(("id", *_FIELDS), r))
    d["enabled"] = bool(d["enabled"])
    return Peripheral(**d)


class PeripheralMixin:
    """Métodos de periféricos para o MachineStore (mesma conexão e mesma trava)."""

    _PERI_COLS = "id, " + ", ".join(_FIELDS)

    def list_peripherals(self, machine_id: int | None = None) -> list[Peripheral]:
        sql = f"SELECT {self._PERI_COLS} FROM peripherals"
        args: tuple = ()
        if machine_id is not None:
            sql += " WHERE machine_id=?"
            args = (machine_id,)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY id", args).fetchall()
        return [_row(r) for r in rows]

    def get_peripheral(self, id: int) -> Peripheral | None:
        with self._lock:
            r = self._conn.execute(f"SELECT {self._PERI_COLS} FROM peripherals WHERE id=?", (id,)).fetchone()
        return _row(r) if r else None

    def add_peripheral(self, p: Peripheral) -> Peripheral:
        p = _validate(p)
        with self._lock, self._conn:
            if not self._conn.execute("SELECT 1 FROM machines WHERE id=?", (p.machine_id,)).fetchone():
                raise KeyError(p.machine_id)
            cur = self._conn.execute(
                f"INSERT INTO peripherals({', '.join(_FIELDS)}) VALUES ({', '.join('?' * len(_FIELDS))})",
                [getattr(p, f) for f in _FIELDS],
            )
        return self.get_peripheral(cur.lastrowid)

    def update_peripheral(self, id: int, changes: dict) -> Peripheral:
        cur = self.get_peripheral(id)
        if cur is None:
            raise KeyError(id)
        data = {k: v for k, v in changes.items() if k in _FIELDS and k != "machine_id" and v is not None}
        new = _validate(Peripheral(**{**asdict(cur), **data}))
        sets = ", ".join(f"{f}=?" for f in _FIELDS)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE peripherals SET {sets} WHERE id=?", [getattr(new, f) for f in _FIELDS] + [id])
        return self.get_peripheral(id)

    def delete_peripheral(self, id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM peripherals WHERE id=?", (id,))

    def delete_machine_peripherals(self, machine_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM peripherals WHERE machine_id=?", (machine_id,))


class PeripheralEventsMixin:
    """Eventos de periférico no Storage da máquina (falta de material, filtro, comunicação)."""

    def open_peripheral_event(self, pid: int, name: str, kind: str, ts: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO peripheral_events(peripheral_id, peripheral_name, kind, started) VALUES (?,?,?,?)",
                (pid, name, kind, ts))

    def close_peripheral_event(self, pid: int, kind: str, ts: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE peripheral_events SET ended=? WHERE peripheral_id=? AND kind=? AND ended IS NULL",
                (ts, pid, kind))

    def open_peripheral_events(self, pid: int) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind FROM peripheral_events WHERE peripheral_id=? AND ended IS NULL", (pid,)).fetchall()
        return {r[0] for r in rows}

    def peripheral_events(self, since: float, limit: int = 500) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT peripheral_id, peripheral_name, kind, started, ended FROM peripheral_events "
                "WHERE started >= ? OR ended IS NULL ORDER BY started DESC LIMIT ?", (since, limit)).fetchall()
        return [{"peripheral_id": p, "peripheral_name": n, "kind": k, "label": EVENT_LABELS.get(k, k),
                 "started": s, "ended": e} for p, n, k, s, e in rows]


# ---- leitura do Shini -----------------------------------------------------
ACAO = ("Desligado", "Standby", "Succao", "AguardandoDescarga", "LimpezaFiltro",
        "AguardandoMotorParar", "AlarmeFiltroEntupido", "AlarmeFaltaMaterial")
IO = ("EntradaFaltaMaterial", "EntradaFiltroEntupido", "SaidaSuccao", "SaidaValvulaSopro", "SaidaAlarme")
PARAMS = (
    ("TempoSuccao", "Tempo de sucção", "s"),
    ("CicloLimpezaFiltro", "Ciclo de limpeza do filtro", "vezes"),
    ("TempoFiltro", "Tempo do filtro", "s"),
    ("TempoChecagemDescarga", "Checagem de descarga", "s"),
    ("StandbyAposMotor", "Standby após o motor", "s"),
    ("LimpezaFiltroAposSuccao", "Limpeza do filtro após sucção", "s"),
    ("EsperaCicloSuccao", "Espera entre sucções", "x10 s"),
    ("ProporcaoMistura", "Proporção de mistura", "%"),
    ("ContagemAlarmeFalta", "Tentativas até alarmar falta", "vezes"),
    ("ContagemParadaFalta", "Tentativas até parar por falta", "vezes"),
    ("HorasMotor", "Horas do motor", "x10 h"),
    ("TempoDeteccaoFalta", "Tempo de detecção de falta", "s"),
    ("AtrasoParadaMotor", "Atraso para parar o motor", "s"),
    ("TotalMisturas", "Total de misturas", ""),
    ("TotalLimpezas", "Total de limpezas", ""),
    ("TotalAlarmesFalta", "Total de alarmes de falta", ""),
)
MAIN = ("Online", "Estado", "AcaoBruta", "IOBruto", "LeiturasOk", "Erros", "SegundosDesdeUltimaLeitura")

SHINI_NODES = (
    [f"Shini.{n}" for n in MAIN]
    + [f"Shini.Acao.{n}" for n in ACAO]
    + [f"Shini.IO.{n}" for n in IO]
    + [f"Shini.Parametros.{n}" for n, _, _ in PARAMS]
)

DISCONNECT_TIMEOUT = 4.0


class ShiniSource:
    """Lê os nós do shini_gw (namespace urn:chenhsong:shini). Só leitura."""

    def __init__(self, url: str):
        self.url = url
        self._client: Client | None = None
        self._nodes: list = []

    async def connect(self) -> None:
        client = Client(self.url, timeout=15, watchdog_intervall=30)
        await client.connect()
        try:
            ns = await client.get_namespace_index(SHINI_NAMESPACE)
        except Exception:
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise RuntimeError(f"o servidor em {self.url} não publica o namespace {SHINI_NAMESPACE}")
        self._client = client
        self._nodes = [client.get_node(ua.NodeId(n, ns)) for n in SHINI_NODES]

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await asyncio.wait_for(client.disconnect(), DISCONNECT_TIMEOUT)
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                client.disconnect_socket()

    async def read(self) -> dict[str, Any]:
        assert self._client is not None
        values = await self._client.read_values(self._nodes)
        return {name[len("Shini."):]: v for name, v in zip(SHINI_NODES, values)}


# ---- Shini simulado (modo demo) ---------------------------------------------
DEMO_PARAMS = {"TempoSuccao": 15, "CicloLimpezaFiltro": 3, "TempoFiltro": 5, "TempoChecagemDescarga": 10,
               "StandbyAposMotor": 30, "LimpezaFiltroAposSuccao": 2, "EsperaCicloSuccao": 6, "ProporcaoMistura": 0,
               "ContagemAlarmeFalta": 3, "ContagemParadaFalta": 5, "HorasMotor": 312, "TempoDeteccaoFalta": 8,
               "AtrasoParadaMotor": 10}
DEMO_CYCLE = 90          # s: um ciclo de abastecimento
DEMO_FALTA_EVERY = 1200  # s: a cada 20 min, um ciclo sem material (alarme de falta)
DEMO_FILTRO_EVERY = 3600 # s: a cada 1 h, 60 s de filtro entupido


class DemoShiniSource:
    """Shini que não existe: imita o ciclo de um alimentador para o modo demo.

    Ciclo de 90 s: standby, sucção (15 s), aguardando descarga, limpeza do filtro e standby de novo.
    A cada 20 min um ciclo vira falta de material, e a cada hora 60 s de filtro entupido, para os
    alarmes e o histórico de eventos aparecerem. Depende só do relógio: igual em toda leitura.
    """

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.reads = 0

    async def connect(self) -> None:
        self.reads = 0

    async def close(self) -> None:
        pass

    def _action(self, now: float) -> str:
        if now % DEMO_FILTRO_EVERY < 60:
            return "AlarmeFiltroEntupido"
        t = now % DEMO_CYCLE
        falta = (now % DEMO_FALTA_EVERY) < DEMO_CYCLE
        if 30 <= t < 45:
            return "AlarmeFaltaMaterial" if falta else "Succao"
        if falta and 45 <= t < 60:
            return "AlarmeFaltaMaterial"
        if 45 <= t < 55:
            return "AguardandoDescarga"
        if 55 <= t < 60:
            return "LimpezaFiltro"
        return "Standby"

    async def read(self) -> dict[str, Any]:
        now = self.clock()
        self.reads += 1
        acao = self._action(now)
        io = {
            "EntradaFaltaMaterial": acao == "AlarmeFaltaMaterial",
            "EntradaFiltroEntupido": acao == "AlarmeFiltroEntupido",
            "SaidaSuccao": acao == "Succao",
            "SaidaValvulaSopro": acao == "LimpezaFiltro",
            "SaidaAlarme": acao.startswith("Alarme"),
        }
        day = now % 86400  # contadores: base fixa + o que "aconteceu" hoje
        cycles = 18420 + int(day // DEMO_CYCLE)
        faltas = 37 + int(day // DEMO_FALTA_EVERY)
        values: dict[str, Any] = {
            "Online": True, "Estado": acao, "AcaoBruta": ACAO.index(acao),
            "IOBruto": sum(1 << i for i, n in enumerate(IO) if io[n]),
            "LeiturasOk": self.reads, "Erros": 0, "SegundosDesdeUltimaLeitura": 1,
        }
        values.update({f"Acao.{n}": n == acao for n in ACAO})
        values.update({f"IO.{n}": v for n, v in io.items()})
        values.update({f"Parametros.{n}": DEMO_PARAMS.get(n, 0) for n, _, _ in PARAMS})
        values["Parametros.TotalMisturas"] = cycles
        values["Parametros.TotalLimpezas"] = cycles // 3
        values["Parametros.TotalAlarmesFalta"] = faltas
        return values


def shini_state(values: dict[str, Any], connected: bool) -> str:
    """Estado resumido para o card: offline, alarme, succao, standby, desligado ou outro."""
    if not connected or not values.get("Online"):
        return "offline"
    if values.get("Acao.AlarmeFaltaMaterial") or values.get("Acao.AlarmeFiltroEntupido"):
        return "alarme"
    if values.get("Acao.Succao"):
        return "succao"
    if values.get("Acao.Desligado"):
        return "desligado"
    if values.get("Acao.Standby"):
        return "standby"
    return "outro"


def shini_events(values: dict[str, Any], connected: bool) -> set[str]:
    """Eventos ativos agora (os que abrem/fecham no histórico)."""
    if not connected or not values.get("Online"):
        return {"sem_comunicacao"}
    active = set()
    if values.get("Acao.AlarmeFaltaMaterial"):
        active.add("falta_material")
    if values.get("Acao.AlarmeFiltroEntupido"):
        active.add("filtro_entupido")
    return active


class PeripheralWatcher:
    """Lê um periférico em segundo plano e registra início e fim de alarmes e falta de comunicação."""

    def __init__(self, peripheral: Peripheral, storage, poll_seconds: float = 5, read_timeout: float = 15,
                 source_factory: Callable[[Peripheral], Any] | None = None):
        self.p = peripheral
        self.storage = storage
        self.poll_seconds = poll_seconds
        self.read_timeout = read_timeout
        self.source = (source_factory or (lambda p: ShiniSource(p.url)))(peripheral)
        self.connected = False
        self.values: dict[str, Any] = {}
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.active: set[str] = storage.open_peripheral_events(peripheral.id)
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"periferico-{self.p.id}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.source.close()

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.source.connect(), self.read_timeout)
                self.last_error = None
                while True:
                    await self.poll_once()
                    await asyncio.sleep(self.poll_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # rede instável: registra e tenta de novo
                if isinstance(exc, asyncio.TimeoutError):
                    self.last_error = f"o periférico não respondeu em {self.read_timeout:.0f} s"
                else:
                    self.last_error = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("%s: %s", self.p.name, self.last_error)
                self.connected = False
                self._events(time.time())
                await self.source.close()
                await asyncio.sleep(5)

    async def poll_once(self) -> None:
        values = await asyncio.wait_for(self.source.read(), self.read_timeout)
        now = time.time()
        self.values = values
        self.connected = True
        self.last_ok = now
        self._events(now)

    def _events(self, now: float) -> None:
        active = shini_events(self.values, self.connected)
        try:
            for kind in active - self.active:
                self.storage.open_peripheral_event(self.p.id, self.p.name, kind, now)
            for kind in self.active - active:
                self.storage.close_peripheral_event(self.p.id, kind, now)
        except Exception:  # histórico nunca derruba a leitura
            log.exception("falha ao registrar evento do periférico %s", self.p.name)
            return
        self.active = active

    @property
    def stale(self) -> bool:
        limit = max(30.0, 4 * self.poll_seconds, self.read_timeout + self.poll_seconds + 5)
        return self.last_ok is not None and time.time() - self.last_ok > limit

    def snapshot(self) -> dict:
        connected = self.connected and not self.stale
        v = self.values
        return {
            **self.p.public(),
            "connected": connected,
            "online": bool(connected and v.get("Online")),
            "state": shini_state(v, connected),
            "estado": v.get("Estado") if connected else "Sem comunicação",
            "last_ok": self.last_ok,
            "last_error": self.last_error,
            "active_events": sorted(self.active),
            "acao": {n: bool(v.get(f"Acao.{n}")) for n in ACAO},
            "io": {n: bool(v.get(f"IO.{n}")) for n in IO},
            "params": [{"key": k, "label": label, "unit": unit, "value": v.get(f"Parametros.{k}")}
                       for k, label, unit in PARAMS],
            "counters": {"leituras_ok": v.get("LeiturasOk"), "erros": v.get("Erros"),
                         "segundos_desde_ultima_leitura": v.get("SegundosDesdeUltimaLeitura")},
        }
