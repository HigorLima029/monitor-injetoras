"""Paradas com login: cada máquina tem as suas; equipe e cliente da máquina informam o motivo.
A lista de motivos é uma só, cuidada pela equipe (conta mãe e técnico)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource
from app.stops import DEFAULT_REASONS


@pytest.fixture
def pa(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    ma = store.add(Machine(None, "Injetora ABC", "demo", "10.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Injetora XYZ", "demo", "10.0.0.2", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz, ma=ma, mx=mx, fleet=fleet)


def _storage(pa, mid):
    return pa.fleet.runtime(mid).collector.storage


def _two_stops(pa, mid):
    st = _storage(pa, mid)
    now = time.time()
    a = st.start_stop(now - 600, ended=now - 300)
    b = st.start_stop(now - 200, "falha", "Emergência acionada")
    return a, b


def test_lista_e_classifica_paradas_da_maquina(pa, client_as):
    cli = client_as("cliente", pa.abc)
    a, b = _two_stops(pa, pa.ma)
    url = f"/api/machines/{pa.ma}/stops"
    r = cli.get(url + "?hours=1").json()
    assert r["unclassified"] == 1 and len(r["stops"]) == 2
    # só escreveu o que aconteceu: vira "Outro"
    r = cli.put(f"{url}/{a}", json={"note": "  esperando o eletricista "})
    assert r.status_code == 200 and r.json()["reason"] == "outro" and r.json()["note"] == "esperando o eletricista"
    assert cli.put(f"{url}/{b}", json={"reason": "nao_existe"}).status_code == 422
    assert cli.put(f"{url}/9999", json={"reason": "falha"}).status_code == 404
    s = cli.get(url + "?hours=1").json()
    assert s["unclassified"] == 0 and {x["label"] for x in s["summary"]} == {"Outro", "Falha / alarme"}


def test_equipe_tambem_classifica(pa, client_as):
    tec = client_as("tecnico")
    a, _ = _two_stops(pa, pa.ma)
    r = tec.put(f"/api/machines/{pa.ma}/stops/{a}", json={"reason": "troca_molde"})
    assert r.status_code == 200 and r.json()["reason_label"]


def test_cliente_nao_ve_nem_mexe_em_parada_de_outra_maquina(pa, client_as):
    cli = client_as("cliente", pa.abc)
    a, _ = _two_stops(pa, pa.mx)
    assert cli.get(f"/api/machines/{pa.mx}/stops").status_code == 404
    assert cli.put(f"/api/machines/{pa.mx}/stops/{a}", json={"reason": "falha"}).status_code == 404
    # o id de uma parada de outra máquina não vale pela máquina dele
    a2, _ = _two_stops(pa, pa.ma)
    assert a == a2  # cada máquina tem o seu banco: os ids se repetem, e cada um fica na sua máquina
    cli.put(f"/api/machines/{pa.ma}/stops/{a2}", json={"reason": "ajuste"})
    assert next(x for x in _storage(pa, pa.mx).stops(0) if x["id"] == a)["reason"] is None


def test_motivos_so_a_equipe_cadastra(pa, client_as):
    cli, tec, mae = client_as("cliente", pa.abc), client_as("tecnico"), client_as("mae")
    assert len(cli.get("/api/stop-reasons").json()["reasons"]) == len(DEFAULT_REASONS)
    assert cli.post("/api/stop-reasons", json={"label": "Falta de energia"}).status_code == 403
    assert cli.put("/api/stop-reasons/ajuste", json={"active": False}).status_code == 403
    assert tec.post("/api/stop-reasons", json={"label": "Falta de energia"}).status_code == 201
    assert mae.put("/api/stop-reasons/outro", json={"active": False}).status_code == 422
    assert len(cli.get("/api/stop-reasons").json()["reasons"]) == len(DEFAULT_REASONS) + 1


def test_classificar_e_cadastrar_motivo_ficam_nos_registros(pa, client_as, accounts):
    cli, mae = client_as("cliente", pa.abc), client_as("mae")
    a, _ = _two_stops(pa, pa.ma)
    cli.put(f"/api/machines/{pa.ma}/stops/{a}", json={"reason": "manutencao", "note": "troca da resistência"})
    mae.post("/api/stop-reasons", json={"label": "Falta de energia"})
    rows = accounts.audit()
    par = [r for r in rows if r["action"] == "parada_classificada"]
    assert par and par[0]["machine_id"] == pa.ma and par[0]["client_id"] == pa.abc
    assert "Manutenção" in par[0]["detail"] and "troca da resistência" in par[0]["detail"]
    assert any(r["action"] == "cadastro" and "Falta de energia" in r["detail"] for r in rows)
