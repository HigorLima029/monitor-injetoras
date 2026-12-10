"""Ordens de produção: fila, início manual, meta x produzido."""
import time

import pytest

from app.machines import Machine, MachineStore
from app.molds import Mold
from app.orders import Order

@pytest.fixture
def store(tmp_path):
    s = MachineStore(str(tmp_path / "m.db"))
    s.add(Machine(None, "Inovance", "inovance", "192.168.10.118"))
    s.add(Machine(None, "JM208", "em63", "10.86.20.253"))
    yield s
    s.close()


def _o(code, planned=100, machine=1, **kw):
    return Order(None, code, "Copinho", planned, machine, **kw)


def test_fila_e_inicio_manual(store):
    a = store.add_order(_o("OP-1"))
    b = store.add_order(_o("OP-2"))
    assert [o.code for o in store.list_orders(1)] == ["OP-1", "OP-2"]
    store.move_order(b.id, -1)  # OP-2 passa na frente
    assert [o.code for o in store.list_orders(1)] == ["OP-2", "OP-1"]
    store.start_order(a.id, now=100)
    with pytest.raises(ValueError):
        store.start_order(b.id)  # uma ordem em andamento por máquina
    assert store.active_order(1).code == "OP-1"
    assert [o.code for o in store.list_orders(1)][0] == "OP-1"  # em andamento vem primeiro


def test_pecas_so_contam_na_ordem_em_andamento(store):
    a = store.add_order(_o("OP-1", planned=100))
    store.add_order_pieces(1, 16)  # ainda na fila: não conta
    store.start_order(a.id)
    store.add_order_pieces(1, 16)
    store.add_order_pieces(2, 50)  # outra máquina
    store.pause_order(a.id)
    store.add_order_pieces(1, 16)  # pausada: não conta
    store.resume_order(a.id)
    store.add_order_pieces(1, 100)
    p = store.get_order(a.id).public()
    assert (p["produced"], p["remaining"], p["over"], p["progress"]) == (116, 0, 16, 116.0)
    done = store.finish_order(a.id, now=999)
    assert done.status == "concluida" and done.finished_at == 999
    store.add_order_pieces(1, 10)
    assert store.get_order(a.id).produced == 116


def test_iniciar_monta_o_molde_da_ordem(store):
    m = store.add_mold(Mold(None, "9000001", "Copinho", 16))
    a = store.add_order(_o("OP-1", mold_id=m.id))
    store.start_order(a.id)
    assert store.active_cavities(1) == 16


def test_validacoes(store):
    store.add_order(_o("OP-1"))
    for bad in (_o("OP-1"), _o(" "), _o("OP-9", planned=0), _o("OP-9", machine=99), _o("OP-9", mold_id=5)):
        with pytest.raises(ValueError):
            store.add_order(bad)
    a = store.add_order(_o("OP-2"))
    store.start_order(a.id)
    with pytest.raises(ValueError):
        store.update_order(a.id, {"machine_id": 2})  # em andamento não troca de máquina
    with pytest.raises(ValueError):
        store.delete_order(a.id)  # só exclui na fila
    assert store.update_order(a.id, {"planned": 500}).planned == 500
    store.finish_order(a.id)
    with pytest.raises(ValueError):
        store.update_order(a.id, {"planned": 1})


def test_coletor_soma_pecas_na_ordem(tmp_path, store):
    from app.collector import Collector
    from app.storage import Storage

    a = store.add_order(_o("OP-1"))
    store.start_order(a.id)
    c = Collector(object(), Storage(str(tmp_path / "h.db")), cavities=lambda: 4,
                  on_pieces=lambda n: store.add_order_pieces(1, n))
    t = time.time()
    c._apply(t, {"ProductionCount": 10.0})
    c._apply(t + 1, {"ProductionCount": 13.0})
    assert store.get_order(a.id).produced == 12


def test_numero_da_ordem_unico_dentro_de_cada_cliente(tmp_path):
    s = MachineStore(str(tmp_path / "m.db"))
    a1 = s.add(Machine(None, "A1", "demo", "10.0.0.1", client_id=1)).id
    a2 = s.add(Machine(None, "A2", "demo", "10.0.0.2", client_id=1)).id
    b1 = s.add(Machine(None, "B1", "demo", "10.0.0.3", client_id=2)).id
    s.add_order(_o("OP-1", machine=a1))
    with pytest.raises(ValueError, match="OP-1"):
        s.add_order(_o("OP-1", machine=a2))  # mesmo cliente, outra máquina: repetido
    assert s.add_order(_o("OP-1", machine=b1)).code == "OP-1"  # outro cliente: pode
    o = s.add_order(_o("OP-2", machine=a2))
    with pytest.raises(ValueError, match="OP-1"):
        s.update_order(o.id, {"code": "OP-1"})
    s.close()


def test_molde_da_ordem_tem_que_ser_do_cliente_da_maquina(tmp_path):
    s = MachineStore(str(tmp_path / "m.db"))
    a1 = s.add(Machine(None, "A1", "demo", "10.0.0.1", client_id=1)).id
    mb = s.add_mold(Mold(None, "M-B", cavities=2, client_id=2)).id
    ma = s.add_mold(Mold(None, "M-A", cavities=2, client_id=1)).id
    with pytest.raises(ValueError, match="outro cliente"):
        s.add_order(_o("OP-1", machine=a1, mold_id=mb))
    o = s.add_order(_o("OP-1", machine=a1, mold_id=ma))
    with pytest.raises(ValueError, match="outro cliente"):
        s.update_order(o.id, {"mold_id": mb})
    s.close()


def test_banco_antigo_perde_o_numero_unico_global(tmp_path):
    import sqlite3
    path = str(tmp_path / "m.db")
    s = MachineStore(path)
    a = s.add(Machine(None, "A", "demo", "10.0.0.1", client_id=1)).id
    b = s.add(Machine(None, "B", "demo", "10.0.0.2", client_id=2)).id
    s.close()
    con = sqlite3.connect(path)  # volta a tabela antiga (código único no Monitor inteiro)
    con.executescript("DROP TABLE orders; CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                      "code TEXT NOT NULL UNIQUE, product TEXT NOT NULL DEFAULT '', planned INTEGER NOT NULL, "
                      "machine_id INTEGER NOT NULL, mold_id INTEGER, due REAL, notes TEXT NOT NULL DEFAULT '', "
                      "status TEXT NOT NULL DEFAULT 'fila', position REAL NOT NULL DEFAULT 0, "
                      "produced REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL, finished_at REAL);")
    con.execute("INSERT INTO orders(code, planned, machine_id, created_at, produced) VALUES ('OP-1', 10, ?, 1, 4)", (a,))
    con.commit(); con.close()
    s = MachineStore(path)
    [old] = s.list_orders(a)
    assert (old.code, old.produced) == ("OP-1", 4)
    assert s.add_order(_o("OP-1", machine=b)).code == "OP-1"
    s.close()
