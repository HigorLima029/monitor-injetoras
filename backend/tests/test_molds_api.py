"""Moldes com login: um catálogo por cliente; equipe e cliente cadastram e trocam o molde."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource


@pytest.fixture
def mo(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    ma = store.add(Machine(None, "Injetora ABC", "demo", "10.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Injetora XYZ", "demo", "10.0.0.2", client_id=xyz)).id
    prep = store.add(Machine(None, "Em preparação", "demo", "10.0.0.3")).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz, ma=ma, mx=mx, prep=prep, store=store)


def _new(c, code, **kw):
    return c.post("/api/molds", json={"code": code, "cavities": 4, **kw})


def test_cliente_ve_e_cadastra_so_os_dele(mo, client_as):
    mae = client_as("mae")
    assert _new(mae, "X-1", client_id=mo.xyz).status_code == 201
    cli = client_as("cliente", mo.abc)
    r = _new(cli, "A-1", client_id=mo.xyz)  # pedir outro cliente não adianta: fica no dele
    assert r.status_code == 201 and r.json()["client_id"] == mo.abc
    lista = cli.get("/api/molds").json()["molds"]
    assert [m["code"] for m in lista] == ["A-1"] and lista[0]["client_name"] == "ABC"
    assert [m["code"] for m in cli.get(f"/api/molds?client_id={mo.xyz}").json()["molds"]] == ["A-1"]


def test_equipe_ve_todos_e_filtra(mo, client_as):
    mae, tec = client_as("mae"), client_as("tecnico")
    _new(mae, "A-1", client_id=mo.abc)
    assert _new(tec, "X-1", client_id=mo.xyz).status_code == 201  # técnico também cadastra
    _new(mae, "S-1")  # sem cliente
    assert [m["code"] for m in tec.get("/api/molds").json()["molds"]] == ["A-1", "S-1", "X-1"]
    assert [m["code"] for m in tec.get(f"/api/molds?client_id={mo.abc}").json()["molds"]] == ["A-1"]
    assert [m["code"] for m in tec.get("/api/molds?client_id=0").json()["molds"]] == ["S-1"]
    assert _new(mae, "Z", client_id=999).status_code == 422  # cliente que não existe
    assert _new(mae, "A-1", client_id=mo.xyz).status_code == 201  # mesmo código em outro cliente


def test_cliente_nao_mexe_em_molde_de_outro(mo, client_as):
    mae = client_as("mae")
    x = _new(mae, "X-1", client_id=mo.xyz).json()["id"]
    cli = client_as("cliente", mo.abc)
    assert cli.put(f"/api/molds/{x}", json={"name": "meu"}).status_code == 404
    assert cli.delete(f"/api/molds/{x}").status_code == 404
    meu = _new(cli, "A-1").json()["id"]
    assert cli.put(f"/api/molds/{meu}", json={"cavities": 8}).json()["cavities"] == 8
    r = cli.put(f"/api/molds/{meu}", json={"client_id": mo.xyz})
    assert r.status_code == 403  # só a equipe muda o dono do molde
    assert cli.delete(f"/api/molds/{meu}").status_code == 204


def test_trocar_o_molde_da_maquina(mo, client_as):
    mae = client_as("mae")
    cli = client_as("cliente", mo.abc)
    meu = _new(cli, "A-1").json()["id"]
    x = _new(mae, "X-1", client_id=mo.xyz).json()["id"]
    r = cli.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": meu})
    assert r.status_code == 200 and r.json()["current"]["mold_code"] == "A-1"
    assert cli.get(f"/api/machines/{mo.ma}/mold").json()["current"]["active_cavities"] == 4
    # molde de outro cliente: o cliente nem sabe que existe
    r = cli.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": x})
    assert r.status_code == 422 and r.json()["detail"] == "Molde não encontrado."
    # a equipe vê o motivo
    r = mae.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": x})
    assert r.status_code == 422 and "outro cliente" in r.json()["detail"]
    assert cli.put(f"/api/machines/{mo.mx}/mold", json={"mold_id": None}).status_code == 404
    assert client_as("tecnico").put(f"/api/machines/{mo.ma}/mold", json={"mold_id": None}).status_code == 200
    # montado: não apaga nem muda de cliente
    cli.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": meu})
    assert cli.delete(f"/api/molds/{meu}").status_code == 409
    assert mae.put(f"/api/molds/{meu}", json={"client_id": mo.xyz}).status_code == 409


def test_lista_mostra_onde_esta_montado_e_a_lista_de_maquinas_traz_o_molde(mo, client_as):
    cli = client_as("cliente", mo.abc)
    meu = _new(cli, "A-1").json()["id"]
    cli.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": meu})
    m = cli.get("/api/molds").json()["molds"][0]
    assert m["mounted_on"] == {"machine_id": mo.ma, "machine_name": "Injetora ABC"}
    maquinas = cli.get("/api/machines").json()["machines"]
    assert maquinas[0]["mold"]["mold_code"] == "A-1"


def test_tudo_fica_nos_registros(mo, client_as, accounts):
    cli = client_as("cliente", mo.abc)
    meu = _new(cli, "A-1").json()["id"]
    cli.put(f"/api/molds/{meu}", json={"name": "Copinho"})
    cli.put(f"/api/machines/{mo.ma}/mold", json={"mold_id": meu})
    reg = accounts.audit(client_id=mo.abc)
    acoes = [(a["action"], a["detail"]) for a in reg]
    assert any(a == "molde_trocado" and "A-1" in d for a, d in acoes)
    assert sum(1 for a, d in acoes if a == "cadastro" and "molde A-1" in d) == 2


def test_mudar_o_cliente_da_maquina_respeita_o_molde_montado(mo, client_as):
    mae = client_as("mae")
    s = _new(mae, "S-1").json()["id"]  # sem cliente, montado na máquina em preparação
    assert mae.put(f"/api/machines/{mo.prep}/mold", json={"mold_id": s}).status_code == 200
    # a máquina vai para a ABC: o molde sem cliente vai junto
    assert mae.put(f"/api/machines/{mo.prep}", json={"client_id": mo.abc}).status_code == 200
    assert mo.store.get_mold(s).client_id == mo.abc
    # o molde agora é da ABC: a máquina não pode ir para a XYZ com ele montado
    r = mae.put(f"/api/machines/{mo.prep}", json={"client_id": mo.xyz})
    assert r.status_code == 409 and "Retire o molde" in r.json()["detail"]
    assert mo.store.get(mo.prep).client_id == mo.abc
    mae.put(f"/api/machines/{mo.prep}/mold", json={"mold_id": None})
    assert mae.put(f"/api/machines/{mo.prep}", json={"client_id": mo.xyz}).status_code == 200
