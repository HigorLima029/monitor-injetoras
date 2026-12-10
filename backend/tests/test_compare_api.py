"""Comparar máquinas com login: cada um compara só as máquinas que enxerga."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource


@pytest.fixture
def cp(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    store.add(Machine(None, "Injetora ABC 1", "demo", "10.0.0.1", client_id=abc))
    store.add(Machine(None, "Injetora ABC 2", "demo", "10.0.0.2", client_id=abc))
    store.add(Machine(None, "Injetora XYZ", "demo", "10.0.0.3", client_id=xyz))
    monkeypatch.setattr(main.app.state, "fleet", Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2)),
                        raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz)


def _names(r):
    return sorted(m["name"] for m in r.json()["machines"])


def test_cliente_compara_so_as_dele(cp, client_as):
    cli = client_as("cliente", cp.abc)
    r = cli.get("/api/compare?period=24h")
    assert r.status_code == 200 and _names(r) == ["Injetora ABC 1", "Injetora ABC 2"]
    assert {m["client"] for m in r.json()["machines"]} == {"ABC"}


def test_equipe_compara_todas_e_filtra_por_cliente(cp, client_as):
    tec = client_as("tecnico")
    assert _names(tec.get("/api/compare?period=7d")) == ["Injetora ABC 1", "Injetora ABC 2", "Injetora XYZ"]
    assert _names(tec.get(f"/api/compare?period=7d&client_id={cp.xyz}")) == ["Injetora XYZ"]
    # cliente não usa o filtro para ver outro cliente
    cli = client_as("cliente", cp.abc)
    assert _names(cli.get(f"/api/compare?period=7d&client_id={cp.xyz}")) == ["Injetora ABC 1", "Injetora ABC 2"]


def test_periodo_invalido(cp, client_as):
    assert client_as("mae").get("/api/compare?period=ontem").status_code == 422
