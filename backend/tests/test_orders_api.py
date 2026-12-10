"""Ordens com login: equipe e o cliente da máquina criam e mexem; cliente só vê as das máquinas dele."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.molds import Mold
from app.sources import SimulatedSource


@pytest.fixture
def od(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    ma = store.add(Machine(None, "Injetora ABC", "demo", "10.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Injetora XYZ", "demo", "10.0.0.2", client_id=xyz)).id
    mold_a = store.add_mold(Mold(None, "M-A", cavities=4, client_id=abc)).id
    mold_x = store.add_mold(Mold(None, "M-X", cavities=2, client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz, ma=ma, mx=mx, mold_a=mold_a, mold_x=mold_x, store=store)


def _new(c, code, machine, **kw):
    return c.post("/api/orders", json={"code": code, "product": "Copinho", "planned": 100, "machine_id": machine, **kw})


def test_fluxo_da_ordem_pelo_cliente(od, client_as):
    cli = client_as("cliente", od.abc)
    r = _new(cli, "OP-1", od.ma, mold_id=od.mold_a)
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    assert r.json()["machine_name"] == "Injetora ABC" and r.json()["mold"]["code"] == "M-A"
    assert _new(cli, "OP-1", od.ma).status_code == 422  # número repetido no mesmo cliente
    assert cli.post(f"/api/orders/{oid}/start").json()["status"] == "andamento"
    assert cli.post(f"/api/orders/{oid}/start").status_code == 409
    assert cli.delete(f"/api/orders/{oid}").status_code == 409
    assert cli.post(f"/api/orders/{oid}/xyz").status_code == 404
    od.store.add_order_pieces(od.ma, 40)
    o = cli.get(f"/api/orders?machine_id={od.ma}").json()["orders"][0]
    assert (o["produced"], o["remaining"], o["progress"]) == (40, 60, 40.0)
    assert cli.post(f"/api/orders/{oid}/finish").json()["status"] == "concluida"


def test_cliente_nao_ve_nem_mexe_em_ordem_de_outro(od, client_as):
    mae, cli = client_as("mae"), client_as("cliente", od.abc)
    ox = _new(mae, "OP-X", od.mx).json()["id"]
    _new(cli, "OP-A", od.ma)
    assert [o["code"] for o in cli.get("/api/orders").json()["orders"]] == ["OP-A"]
    assert cli.get(f"/api/orders?machine_id={od.mx}").status_code == 404
    assert cli.put(f"/api/orders/{ox}", json={"planned": 5}).status_code == 404
    assert cli.delete(f"/api/orders/{ox}").status_code == 404
    assert cli.post(f"/api/orders/{ox}/start").status_code == 404
    # criar numa máquina de outro cliente, ou com molde de outro cliente: não deixa
    assert _new(cli, "OP-B", od.mx).status_code == 422
    assert _new(cli, "OP-C", od.ma, mold_id=od.mold_x).status_code == 422
    oa = cli.get("/api/orders").json()["orders"][0]["id"]
    assert cli.put(f"/api/orders/{oa}", json={"machine_id": od.mx}).status_code == 422
    # o mesmo número em outro cliente é permitido e não revela nada
    assert _new(cli, "OP-X", od.ma).status_code == 201


def test_equipe_ve_todas_e_tecnico_tambem_mexe(od, client_as):
    mae, tec = client_as("mae"), client_as("tecnico")
    _new(mae, "OP-A", od.ma)
    assert _new(tec, "OP-X", od.mx, mold_id=od.mold_x).status_code == 201
    assert sorted(o["code"] for o in tec.get("/api/orders").json()["orders"]) == ["OP-A", "OP-X"]
    r = _new(mae, "OP-Z", od.ma, mold_id=od.mold_x)
    assert r.status_code == 422 and "outro cliente" in r.json()["detail"]


def test_ordens_ficam_nos_registros(od, client_as, accounts):
    cli = client_as("cliente", od.abc)
    oid = _new(cli, "OP-1", od.ma).json()["id"]
    cli.put(f"/api/orders/{oid}", json={"planned": 200})
    cli.post(f"/api/orders/{oid}/start")
    rows = [r for r in accounts.audit() if r["machine_id"] == od.ma]
    details = " | ".join(r["detail"] for r in rows)
    assert all(r["client_id"] == od.abc for r in rows)
    assert "criou a ordem OP-1" in details and "alterou a ordem OP-1" in details and "iniciou a ordem OP-1" in details
    assert {r["action"] for r in rows} == {"cadastro", "ordem"}
