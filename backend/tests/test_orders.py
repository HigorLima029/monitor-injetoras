"""Ordens de produção: fila, início manual, meta x produzido."""
import time
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore
from app.molds import Mold
from app.orders import Order

ETAPA_B = "Etapa B da junção com a main: esta tela ainda usa a máquina aberta; volta adaptada ao login"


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


@pytest.mark.skip(reason=ETAPA_B)
def test_api_de_ordens(tmp_path):
    from fastapi.testclient import TestClient

    from app import main
    from app.manager import MachineManager

    store = MachineStore(str(tmp_path / "m.db"))
    store.set_active(store.add(Machine(None, "Demo", "demo", "127.0.0.1")).id)
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=0.05, full_poll_seconds=0.2,
        retention_days=7, vnc_tcp_port=0, vnc_tcp_bind="127.0.0.1", vnc_control_timeout=300,
        vnc_audit_path=None, ads_local_net_id="",
    )
    main.app.state.manager = MachineManager(store, cfg)
    try:
        with TestClient(main.app) as client:
            r = client.post("/api/orders", json={"code": "OP-1", "product": "Copinho", "planned": 100, "machine_id": 1})
            assert r.status_code == 201, r.text
            oid = r.json()["id"]
            assert r.json()["machine_name"] == "Demo" and r.json()["status"] == "fila"
            assert client.post("/api/orders", json={"code": "OP-1", "planned": 5, "machine_id": 1}).status_code == 422
            assert client.post(f"/api/orders/{oid}/start").json()["status"] == "andamento"
            assert client.post(f"/api/orders/{oid}/start").status_code == 409
            assert client.delete(f"/api/orders/{oid}").status_code == 409
            assert client.post(f"/api/orders/{oid}/xyz").status_code == 404
            store.add_order_pieces(1, 40)
            o = client.get("/api/orders?machine_id=1").json()["orders"][0]
            assert (o["produced"], o["remaining"], o["progress"]) == (40, 60, 40.0)
            assert client.post(f"/api/orders/{oid}/finish").json()["status"] == "concluida"
    finally:
        del main.app.state.manager
