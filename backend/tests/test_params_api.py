"""Histórico de parâmetros com login: por máquina. Só leitura da máquina: o Monitor nunca escreve nela.
'Ignorar variável' (equipe e o cliente da máquina) só esconde da lista desta máquina."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource


@pytest.fixture
def pr(tmp_path, monkeypatch, accounts):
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


def _changes(pr, mid):
    pr.fleet.runtime(mid).collector.storage.add_param_changes(
        time.time() - 60, [("TempZ1", 240.0, 250.0), ("Clamp1Pres", 80.0, 85.5)])


def test_historico_e_ignorar_por_maquina(pr, client_as):
    cli = client_as("cliente", pr.abc)
    _changes(pr, pr.ma)
    _changes(pr, pr.mx)
    url = f"/api/machines/{pr.ma}"
    r = cli.get(url + "/param-changes?hours=1").json()
    labels = {c["tag"]: c["label"] for c in r["changes"]}
    assert labels["Clamp1Pres"] == "Fechamento, estágio 1: pressão" and len(r["changes"]) == 2
    assert cli.put(url + "/param-ignore", json={"tag": "Clamp1Pres"}).status_code == 200
    r = cli.get(url + "/param-changes?hours=1").json()
    assert [c["tag"] for c in r["changes"]] == ["TempZ1"] and r["ignored"][0]["tag"] == "Clamp1Pres"
    # a outra máquina não muda (e o cliente nem a vê)
    tec = client_as("tecnico")
    assert len(tec.get(f"/api/machines/{pr.mx}/param-changes?hours=1").json()["changes"]) == 2
    assert cli.get(f"/api/machines/{pr.mx}/param-changes").status_code == 404
    assert cli.put(f"/api/machines/{pr.mx}/param-ignore", json={"tag": "TempZ1"}).status_code == 404
    assert cli.put(url + "/param-ignore", json={"tag": "  "}).status_code == 422


def test_ignorar_fica_nos_registros(pr, client_as, accounts):
    cli = client_as("cliente", pr.abc)
    cli.put(f"/api/machines/{pr.ma}/param-ignore", json={"tag": "Clamp1Pres"})
    cli.put(f"/api/machines/{pr.ma}/param-ignore", json={"tag": "Clamp1Pres", "ignored": False})
    rows = [r for r in accounts.audit() if r["machine_id"] == pr.ma and r["action"] == "cadastro"]
    assert len(rows) == 2 and all(r["client_id"] == pr.abc for r in rows)
    assert {r["detail"] for r in rows} == {
        "parou de acompanhar Fechamento, estágio 1: pressão na máquina Injetora ABC",
        "voltou a acompanhar Fechamento, estágio 1: pressão na máquina Injetora ABC"}
