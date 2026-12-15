"""Cadastro de máquinas em SQLite (substitui a edição do .env para escolher a injetora)."""
from __future__ import annotations

import logging
import shutil
import sqlite3
import threading
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from urllib.parse import urlparse

from .molds import MOLD_SCHEMA, MoldMixin
from .orders import ORDER_SCHEMA, OrderMixin
from .peripherals import PERIPHERAL_SCHEMA, PeripheralMixin
from .stops import REASON_SCHEMA, ReasonMixin

log = logging.getLogger(__name__)

KINDS = ("chy", "chy_painel", "em63", "ads", "inovance", "demo")
_PROFILE = {"chy": "chy", "chy_painel": "chy_painel", "em63": "em63", "ads": "ads", "inovance": "inovance", "demo": "chy"}
_NAMESPACE = {"chy": 1, "chy_painel": 1, "em63": 6, "ads": 1, "inovance": 1, "demo": 1}
_SECRETS = ("vnc_view_password", "vnc_control_password")
_NULLABLE = ("namespace", "vnc_enabled", "client_id")  # None = padrão do tipo
# Campos que mudam a conexão com a máquina: só eles exigem reabrir a máquina aberta.
CONNECTION_FIELDS = ("kind", "host", "opcua_port", "namespace", "ams_net_id", "ads_port",
                     "vnc_enabled", "vnc_port", *_SECRETS)

SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    host TEXT NOT NULL,
    client TEXT NOT NULL DEFAULT 'Chen Hsong',  -- legado: só lido pela migração para client_id
    client_id INTEGER,
    opcua_port INTEGER NOT NULL DEFAULT 4840,
    namespace INTEGER,
    ams_net_id TEXT NOT NULL DEFAULT '',
    ads_port INTEGER NOT NULL DEFAULT 801,
    vnc_enabled INTEGER,
    vnc_port INTEGER NOT NULL DEFAULT 5900,
    vnc_view_password TEXT NOT NULL DEFAULT '',
    vnc_control_password TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    stop_min_seconds INTEGER NOT NULL DEFAULT 120,
    shifts TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


@dataclass
class Machine:
    id: int | None
    name: str
    kind: str
    host: str
    client_id: int | None = None
    opcua_port: int = 4840
    namespace: int | None = None  # None = padrão do tipo
    ams_net_id: str = ""
    ads_port: int = 801
    vnc_enabled: bool | None = None  # None = padrão do tipo (só em63)
    vnc_port: int = 5900
    vnc_view_password: str = ""
    vnc_control_password: str = ""
    notes: str = ""
    stop_min_seconds: int = 120  # parada só conta a partir deste tempo sem ciclo (micro-paradas não)
    shifts: str = ""  # turnos "06:00-14:00, 14:00-22:00"; vazio = dia inteiro (OEE)

    @property
    def profile(self) -> str:
        return _PROFILE.get(self.kind, "chy")

    @property
    def opcua_url(self) -> str:
        return f"opc.tcp://{self.host}:{self.opcua_port}"

    @property
    def status_port(self) -> int:
        return 48898 if self.kind == "ads" else self.opcua_port

    @property
    def effective_namespace(self) -> int:
        return self.namespace if self.namespace is not None else _NAMESPACE.get(self.kind, 1)

    @property
    def effective_vnc_enabled(self) -> bool:
        return self.vnc_enabled if self.vnc_enabled is not None else self.kind == "em63"

    def public(self) -> dict:
        """Visão segura para o navegador: nunca inclui as senhas VNC."""
        d = {k: v for k, v in asdict(self).items() if k not in _SECRETS}
        d["namespace"] = self.effective_namespace
        d["vnc_enabled"] = self.effective_vnc_enabled
        d["has_view_password"] = bool(self.vnc_view_password)
        d["has_control_password"] = bool(self.vnc_control_password)
        d["profile"] = self.profile
        d["opcua_url"] = self.opcua_url
        d["vnc_sem_senha"] = (self.kind == "em63" and self.effective_vnc_enabled
                              and not self.vnc_view_password and not self.vnc_control_password)
        return d


_FIELDS = [f.name for f in fields(Machine) if f.name != "id"]


def _validate(m: Machine) -> None:
    if m.kind not in KINDS:
        raise ValueError(f"tipo desconhecido: {m.kind!r}")
    if not (m.host or "").strip():
        raise ValueError("host vazio")
    for nome in ("opcua_port", "ads_port", "vnc_port"):
        p = getattr(m, nome)
        if not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 65535:
            raise ValueError(f"porta inválida em {nome}: {p!r}")
    s = m.stop_min_seconds
    if not isinstance(s, int) or isinstance(s, bool) or not 30 <= s <= 24 * 3600:
        raise ValueError("tempo mínimo de parada deve ficar entre 30 s e 24 h")
    from .oee import parse_shifts
    m.shifts = ", ".join(x.strip() for x in (m.shifts or "").replace(";", ",").split(",") if x.strip())
    parse_shifts(m.shifts)  # levanta ValueError com a mensagem do turno errado


def _row_to_machine(row: sqlite3.Row | tuple) -> Machine:
    d = dict(zip(["id", *_FIELDS], row))
    if d["vnc_enabled"] is not None:
        d["vnc_enabled"] = bool(d["vnc_enabled"])
    return Machine(**d)


class MachineStore(MoldMixin, ReasonMixin, OrderMixin, PeripheralMixin):
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self._conn.executescript(SCHEMA + MOLD_SCHEMA + REASON_SCHEMA + ORDER_SCHEMA + PERIPHERAL_SCHEMA)
        # bancos criados antes de cada recurso ganham as colunas novas
        for table, col, ddl in (
            ("machines", "client_id", "INTEGER"),  # banco criado antes das contas
            ("machines", "stop_min_seconds", "INTEGER NOT NULL DEFAULT 120"),
            ("machines", "shifts", "TEXT NOT NULL DEFAULT ''"),
            ("molds", "std_cycle", "REAL"),
            ("mold_mounts", "std_cycle", "REAL"),
            ("stop_reasons", "planned", "INTEGER NOT NULL DEFAULT 0"),
        ):
            cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                if table == "stop_reasons":
                    self._conn.execute("UPDATE stop_reasons SET planned=1 WHERE code IN ('intervalo','manutencao','desligada')")
        self._conn.commit()
        self._lock = threading.Lock()
        self._migrate_molds()  # catálogo de moldes por cliente
        self._migrate_orders()  # número da ordem único por cliente
        self.seed_reasons()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    _COLS = ", ".join(["id", *_FIELDS])

    def list(self) -> list[Machine]:
        with self._lock:
            rows = self._conn.execute(f"SELECT {self._COLS} FROM machines ORDER BY id").fetchall()
        return [_row_to_machine(r) for r in rows]

    def get(self, id: int) -> Machine | None:
        with self._lock:
            row = self._conn.execute(f"SELECT {self._COLS} FROM machines WHERE id=?", (id,)).fetchone()
        return _row_to_machine(row) if row else None

    def add(self, m: Machine) -> Machine:
        _validate(m)
        cols = ", ".join(_FIELDS)
        marks = ", ".join("?" * len(_FIELDS))
        vals = [getattr(m, f) for f in _FIELDS]
        with self._lock, self._conn:
            cur = self._conn.execute(f"INSERT INTO machines({cols}) VALUES ({marks})", vals)
            new_id = cur.lastrowid
        return self.get(new_id)

    def update(self, id: int, changes: dict) -> Machine:
        """Edição parcial. Senha vazia ou ausente = mantém a atual; clear_<senha>=True apaga.

        Trocar o IP ou a porta VNC sem digitar a senha de novo apaga as senhas guardadas: senão,
        quem edita o cadastro poderia apontar o hub para outro endereço e capturar a resposta VNC.
        """
        cur = self.get(id)
        if cur is None:
            raise KeyError(id)
        data = {k: v for k, v in changes.items() if k in _FIELDS}
        for k, v in data.items():
            if v is None and k not in _NULLABLE:
                raise ValueError(f"{k} não pode ficar vazio")
        fresh = {s for s in _SECRETS if data.get(s)}
        for s in _SECRETS:
            if s not in fresh:
                data.pop(s, None)
            if changes.get(f"clear_{s}"):
                if s in fresh:
                    raise ValueError("não dá para trocar e remover a mesma senha ao mesmo tempo")
                data[s] = ""
        new = Machine(**{**asdict(cur), **data})
        if (new.host, new.vnc_port) != (cur.host, cur.vnc_port):
            gone = [s for s in _SECRETS if s not in fresh and getattr(new, s)]
            for s in gone:
                setattr(new, s, "")
            if gone:
                log.warning("máquina %s: IP ou porta VNC mudou sem senha nova; senhas VNC guardadas apagadas", id)
        _validate(new)
        sets = ", ".join(f"{f}=?" for f in _FIELDS)
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE machines SET {sets} WHERE id=?", [getattr(new, f) for f in _FIELDS] + [id]
            )
        return self.get(id)

    def delete(self, id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM machines WHERE id=?", (id,))
            self._conn.execute(
                "UPDATE mold_mounts SET removed_at=strftime('%s','now') WHERE machine_id=? AND removed_at IS NULL",
                (id,),
            )
            self._conn.execute("DELETE FROM kv WHERE key='active_id' AND value=?", (str(id),))
            self._conn.execute("DELETE FROM peripherals WHERE machine_id=?", (id,))

    def legacy_client_names(self) -> list[tuple[int, str]]:
        """(id, texto antigo do cliente) das máquinas ainda sem client_id; só para a migração."""
        with self._lock:
            return [(r[0], r[1]) for r in self._conn.execute(
                "SELECT id, client FROM machines WHERE client_id IS NULL ORDER BY id")]

    def get_flag(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_flag(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO kv(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def assign_clients(self, mapping: dict[int, int]) -> None:
        """Define client_id de várias máquinas de uma vez (machine_id -> client_id)."""
        with self._lock, self._conn:
            self._conn.executemany("UPDATE machines SET client_id=? WHERE id=?",
                                   [(c, m) for m, c in mapping.items()])

    def active_id(self) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key='active_id'").fetchone()
        return int(row[0]) if row else None

    def set_active(self, id: int) -> None:
        with self._lock, self._conn:
            if not self._conn.execute("SELECT 1 FROM machines WHERE id=?", (id,)).fetchone():
                raise KeyError(id)
            self._conn.execute(
                "INSERT INTO kv(key, value) VALUES ('active_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(id),),
            )


def seed_from_settings(store: MachineStore, settings, machines_dir: str) -> None:
    """Cadastro vazio: cria a máquina do .env (ou demo com SIMULATE=1) e migra o histórico.

    Também repara um seed incompleto: sem máquina ativa válida, ativa a primeira.
    """
    created: Machine | None = None
    if not store.list():
        try:
            created = _seed_machine(store, settings)
        except ValueError as exc:  # OPCUA_URL inválido: sobe com o cadastro vazio
            log.warning("não consegui importar a máquina do .env (OPCUA_URL inválido: %s); "
                        "cadastre a máquina na página Máquinas", exc)
    machines = store.list()
    if not machines:
        return
    active = store.active_id()
    if active is None or store.get(active) is None:
        store.set_active(machines[0].id)
    if created is not None:
        try:
            mdir = Path(machines_dir)
            mdir.mkdir(parents=True, exist_ok=True)
            old_db = Path(settings.db_path)
            for src, dst in (
                (old_db, mdir / f"{created.id}.db"),
                (old_db.with_name("tags_cache.json"), mdir / f"{created.id}_tags.json"),
            ):
                if src.exists() and not dst.exists():
                    shutil.copy2(src, dst)
        except Exception:  # cópia do histórico nunca bloqueia a inicialização
            log.exception("falha ao migrar histórico da máquina %s", created.id)
        if getattr(settings, "simulate", False):  # cadastro vazio + simulador = demonstração
            try:  # demonstração: frota de 5 injetoras com 7 dias de histórico, moldes e ordens
                from .demo_seed import seed_fleet, seed_orders
                if getattr(settings, "demo_fleet", True):
                    seed_fleet(store, machines_dir, first_id=created.id)
                else:
                    seed_orders(store, created.id)
            except Exception:
                log.exception("falha ao montar a frota do demo")


def _seed_machine(store: MachineStore, settings) -> Machine:
    u = urlparse(settings.opcua_url)
    host = u.hostname or ""
    if not host:
        raise ValueError("sem IP/nome no endereço")
    port = u.port or 4840  # porta malformada levanta ValueError
    if settings.simulate:
        kind = "demo"
    else:
        kind = settings.profile if settings.profile in ("chy", "em63", "ads", "inovance") else "chy"
    ns = settings.namespace if settings.namespace != 1 else None
    notes = ""
    vnc_host = (getattr(settings, "vnc_host", "") or "").strip()
    if vnc_host and vnc_host != host:
        notes = (f"VNC_HOST do .env antigo: {vnc_host} "
                 "(diferente do IP OPC-UA; ajuste se necessário)")
        log.warning("VNC_HOST %s difere do host OPC-UA %s; registrado em notes", vnc_host, host)
    return store.add(Machine(
        None, settings.machine_name, kind, host,
        opcua_port=port, namespace=ns, notes=notes,
        vnc_enabled=getattr(settings, "vnc_enabled", None),
        vnc_port=getattr(settings, "vnc_port", 5900),
        vnc_view_password=getattr(settings, "vnc_view_password", ""),
        vnc_control_password=getattr(settings, "vnc_control_password", ""),
    ))
