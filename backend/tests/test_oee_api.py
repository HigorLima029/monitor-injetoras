"""OEE com login: por máquina. Turnos e tempo mínimo de parada: equipe e o cliente da máquina ajustam."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource


@pytest.fixture
def oe(tmp_path, monkeypatch, accounts):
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
    return SimpleNamespace(abc=abc, xyz=xyz, ma=ma, mx=mx, store=store)


def test_oee_da_maquina(oe, client_as):
    cli = client_as("cliente", oe.abc)
    r = cli.get(f"/api/machines/{oe.ma}/oee")
    assert r.status_code == 200 and r.json()["label"] == "Hoje" and "oee" in r.json()
    assert cli.get(f"/api/machines/{oe.ma}/oee?period=24h").json()["label"] == "Últimas 24 h"
    assert cli.get(f"/api/machines/{oe.ma}/oee?period=xx").status_code == 422
    d = cli.get(f"/api/machines/{oe.ma}/oee/daily?days=3").json()
    assert d["shifts"] == "" and isinstance(d["rows"], list)
    assert cli.get(f"/api/machines/{oe.mx}/oee").status_code == 404
    assert cli.get(f"/api/machines/{oe.mx}/oee/daily").status_code == 404


def test_cliente_ajusta_turnos_e_parada_minima_da_maquina_dele(oe, client_as):
    cli = client_as("cliente", oe.abc)
    url = f"/api/machines/{oe.ma}/oee-settings"
    assert cli.get(url).json() == {"stop_min_seconds": 120, "shifts": ""}
    r = cli.put(url, json={"shifts": "06:00-14:00; 14:00-22:00", "stop_min_seconds": 300})
    assert r.status_code == 200 and r.json() == {"stop_min_seconds": 300, "shifts": "06:00-14:00, 14:00-22:00"}
    m = oe.store.get(oe.ma)
    assert (m.stop_min_seconds, m.shifts) == (300, "06:00-14:00, 14:00-22:00")
    assert cli.get(f"/api/machines/{oe.ma}/oee/daily?days=1").json()["shifts"] == "06:00-14:00, 14:00-22:00"
    # outra máquina: não existe para ele
    assert cli.put(f"/api/machines/{oe.mx}/oee-settings", json={"stop_min_seconds": 300}).status_code == 404
    assert oe.store.get(oe.mx).stop_min_seconds == 120


def test_valida_turnos_e_tempo_minimo(oe, client_as):
    tec = client_as("tecnico")
    url = f"/api/machines/{oe.ma}/oee-settings"
    assert tec.put(url, json={"shifts": "6h às 14h"}).status_code == 422
    assert tec.put(url, json={"stop_min_seconds": 10}).status_code == 422
    assert tec.put(url, json={"stop_min_seconds": 600}).status_code == 200  # técnico também ajusta
    assert oe.store.get(oe.ma).shifts == ""


def test_ajuste_fica_nos_registros(oe, client_as, accounts):
    cli = client_as("cliente", oe.abc)
    cli.put(f"/api/machines/{oe.ma}/oee-settings", json={"shifts": "06:00-14:00", "stop_min_seconds": 180})
    cli.put(f"/api/machines/{oe.ma}/oee-settings", json={"shifts": "06:00-14:00"})  # nada mudou: não registra
    rows = [r for r in accounts.audit() if r["action"] == "cadastro" and r["machine_id"] == oe.ma]
    assert len(rows) == 1 and rows[0]["client_id"] == oe.abc
    assert "turnos 06:00-14:00" in rows[0]["detail"] and "parada mínima 3 min" in rows[0]["detail"]
