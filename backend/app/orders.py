"""Ordens de produção: fila por máquina, início manual, meta x produzido.

As peças contam para a ordem em andamento da máquina (as mesmas peças = ciclos x cavidades
do molde). O Monitor nunca comanda a máquina: atingir a meta só gera aviso; quem conclui a
ordem é a pessoa.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass

ORDER_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    product TEXT NOT NULL DEFAULT '',
    planned INTEGER NOT NULL,
    machine_id INTEGER NOT NULL,
    mold_id INTEGER,
    due REAL,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'fila',
    position REAL NOT NULL DEFAULT 0,
    produced REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS ix_orders_machine ON orders(machine_id, status);
"""

QUEUED, RUNNING, PAUSED, DONE = "fila", "andamento", "pausada", "concluida"
ACTIVE = (RUNNING, PAUSED)
_COLS = ("id", "code", "product", "planned", "machine_id", "mold_id", "due", "notes", "status",
         "position", "produced", "created_at", "started_at", "finished_at")
_EDITABLE = ("code", "product", "planned", "machine_id", "mold_id", "due", "notes")


@dataclass
class Order:
    id: int | None
    code: str
    product: str
    planned: int
    machine_id: int
    mold_id: int | None = None
    due: float | None = None
    notes: str = ""
    status: str = QUEUED
    position: float = 0
    produced: float = 0
    created_at: float = 0
    started_at: float | None = None
    finished_at: float | None = None

    def public(self) -> dict:
        d = asdict(self)
        d["produced"] = int(self.produced)
        d["remaining"] = max(0, self.planned - int(self.produced))
        d["progress"] = round(100 * self.produced / self.planned, 1) if self.planned else 0
        d["over"] = max(0, int(self.produced) - self.planned)
        return d


def _validate(o: Order) -> Order:
    o.code = (o.code or "").strip()
    o.product = (o.product or "").strip()
    if not o.code:
        raise ValueError("informe o número da ordem")
    if isinstance(o.planned, bool) or not isinstance(o.planned, int) or not 1 <= o.planned <= 100_000_000:
        raise ValueError("a quantidade planejada deve ser um número inteiro maior que zero")
    return o


class OrderMixin:
    """Ordens no cadastro (mesma conexão/trava do MachineStore)."""

    def _order_rows(self, where: str = "", params: tuple = ()) -> list[Order]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(_COLS)} FROM orders {where} "
                "ORDER BY CASE status WHEN 'andamento' THEN 0 WHEN 'pausada' THEN 1 WHEN 'fila' THEN 2 ELSE 3 END, "
                "CASE WHEN status='concluida' THEN -finished_at ELSE position END, id",
                params,
            ).fetchall()
        return [Order(*r) for r in rows]

    def list_orders(self, machine_id: int | None = None, done_limit: int = 50) -> list[Order]:
        where, params = ("WHERE machine_id=?", (machine_id,)) if machine_id else ("", ())
        rows = self._order_rows(where, params)
        done = [o for o in rows if o.status == DONE][:done_limit]
        return [o for o in rows if o.status != DONE] + done

    def get_order(self, id: int) -> Order | None:
        r = self._order_rows("WHERE id=?", (id,))
        return r[0] if r else None

    def active_order(self, machine_id: int) -> Order | None:
        r = self._order_rows("WHERE machine_id=? AND status IN ('andamento','pausada')", (machine_id,))
        return r[0] if r else None

    def _migrate_orders(self) -> None:
        """Banco antigo (número da ordem único no Monitor inteiro): refaz a tabela sem essa
        trava; o número passa a ser único dentro de cada cliente (checado em _check_refs)."""
        with self._lock, self._conn:
            ddl = self._conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'").fetchone()[0]
            if "UNIQUE" not in ddl.upper():
                return
            cols = ", ".join(_COLS)
            self._conn.execute("ALTER TABLE orders RENAME TO orders_old")
            self._conn.execute("DROP INDEX IF EXISTS ix_orders_machine")
            self._conn.executescript(ORDER_SCHEMA)
            self._conn.execute(f"INSERT INTO orders({cols}) SELECT {cols} FROM orders_old")
            self._conn.execute("DROP TABLE orders_old")

    def _check_refs(self, o: Order) -> None:
        machine = self.get(o.machine_id)
        if machine is None:
            raise ValueError("máquina não encontrada")
        if o.mold_id is not None:
            mold = self.get_mold(o.mold_id)
            if mold is None:
                raise ValueError("molde não encontrado")
            if mold.client_id != machine.client_id:
                raise ValueError("o molde é de outro cliente: escolha um molde do cliente desta máquina")
        # número da ordem: único entre as ordens das máquinas do mesmo cliente
        with self._lock:
            dup = self._conn.execute(
                "SELECT 1 FROM orders o JOIN machines m ON m.id = o.machine_id "
                "WHERE o.code = ? AND IFNULL(m.client_id, 0) = ? AND o.id IS NOT ?",
                (o.code, machine.client_id or 0, o.id)).fetchone()
        if dup:
            raise ValueError(f"já existe uma ordem com o número {o.code}")

    def add_order(self, o: Order, now: float | None = None) -> Order:
        o = _validate(o)
        self._check_refs(o)
        now = time.time() if now is None else now
        try:
            with self._lock, self._conn:
                last = self._conn.execute(
                    "SELECT COALESCE(MAX(position), 0) FROM orders WHERE machine_id=?", (o.machine_id,)
                ).fetchone()[0]
                cur = self._conn.execute(
                    "INSERT INTO orders(code, product, planned, machine_id, mold_id, due, notes, status, position, "
                    "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (o.code, o.product, o.planned, o.machine_id, o.mold_id, o.due, o.notes or "", QUEUED,
                     last + 1, now),
                )
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ValueError(f"já existe uma ordem com o número {o.code}") from exc
            raise
        return self.get_order(cur.lastrowid)

    def update_order(self, id: int, changes: dict) -> Order:
        cur = self.get_order(id)
        if cur is None:
            raise KeyError(id)
        data = {k: v for k, v in changes.items() if k in _EDITABLE}
        if cur.status == DONE:
            raise ValueError("ordem concluída não pode ser alterada")
        if cur.status != QUEUED and "machine_id" in data and data["machine_id"] != cur.machine_id:
            raise ValueError("só dá para trocar a máquina de uma ordem que ainda está na fila")
        new = _validate(Order(**{**asdict(cur), **data}))
        self._check_refs(new)
        sets = ", ".join(f"{k}=?" for k in _EDITABLE)
        try:
            with self._lock, self._conn:
                self._conn.execute(f"UPDATE orders SET {sets} WHERE id=?",
                                   tuple(getattr(new, k) for k in _EDITABLE) + (id,))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ValueError(f"já existe uma ordem com o número {new.code}") from exc
            raise
        return self.get_order(id)

    def delete_order(self, id: int) -> None:
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status != QUEUED:
            raise ValueError("só dá para excluir ordem que ainda está na fila")
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM orders WHERE id=?", (id,))

    def _set_status(self, id: int, status: str, **cols) -> Order:
        extra = "".join(f", {k}=?" for k in cols)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE orders SET status=?{extra} WHERE id=?", (status, *cols.values(), id))
        return self.get_order(id)

    def start_order(self, id: int, now: float | None = None) -> Order:
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status != QUEUED:
            raise ValueError("essa ordem não está na fila")
        running = self.active_order(o.machine_id)
        if running:
            raise ValueError(f"a máquina já tem a ordem {running.code} em andamento; conclua ou pause antes")
        now = time.time() if now is None else now
        if o.mold_id is not None:
            self.mount_mold(o.machine_id, o.mold_id, now=now)  # o molde da ordem vai para a máquina
        return self._set_status(id, RUNNING, started_at=now)

    def pause_order(self, id: int) -> Order:
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status != RUNNING:
            raise ValueError("só dá para pausar uma ordem em andamento")
        return self._set_status(id, PAUSED)

    def resume_order(self, id: int) -> Order:
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status != PAUSED:
            raise ValueError("só dá para retomar uma ordem pausada")
        return self._set_status(id, RUNNING)

    def finish_order(self, id: int, now: float | None = None) -> Order:
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status not in ACTIVE:
            raise ValueError("só dá para concluir uma ordem em andamento ou pausada")
        return self._set_status(id, DONE, finished_at=time.time() if now is None else now)

    def move_order(self, id: int, direction: int) -> Order:
        """Sobe (-1) ou desce (+1) a ordem na fila da máquina."""
        o = self.get_order(id)
        if o is None:
            raise KeyError(id)
        if o.status != QUEUED:
            raise ValueError("só dá para reordenar ordens que estão na fila")
        queue = [x for x in self.list_orders(o.machine_id) if x.status == QUEUED]
        i = next(k for k, x in enumerate(queue) if x.id == id)
        j = i + (1 if direction > 0 else -1)
        if 0 <= j < len(queue):
            other = queue[j]
            with self._lock, self._conn:
                self._conn.execute("UPDATE orders SET position=? WHERE id=?", (other.position, o.id))
                self._conn.execute("UPDATE orders SET position=? WHERE id=?", (o.position, other.id))
        return self.get_order(id)

    def add_order_pieces(self, machine_id: int, pieces: float) -> None:
        """Peças novas da máquina vão para a ordem em andamento dela (se houver)."""
        if pieces <= 0:
            return
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE orders SET produced=produced+? WHERE machine_id=? AND status='andamento'",
                (pieces, machine_id),
            )
