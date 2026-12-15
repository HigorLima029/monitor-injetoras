"""Painel da fábrica com login: todas as máquinas que a pessoa vê, com números de hoje e alarmes."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource


@pytest.fixture
def fp(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    a1 = store.add(Machine(None, "ABC 1", "demo", "10.0.0.1", client_id=abc)).id
    a2 = store.add(Machine(None, "ABC 2", "demo", "10.0.0.2", client_id=abc)).id
    x1 = store.add(Machine(None, "XYZ 1", "demo", "10.0.0.3", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz, a1=a1, a2=a2, x1=x1, fleet=fleet)


def _alarm(fp, mid, tag, ago):
    st = fp.fleet.runtime(mid).collector.storage
    st.open_alarm(tag, time.time() - ago)
    st.close_alarm(tag, time.time() - ago + 60)


def test_cliente_ve_so_as_maquinas_e_alarmes_dele(fp, client_as):
    cli = client_as("cliente", fp.abc)
    _alarm(fp, fp.a1, "Alarm_EmergencyStop", 600)
    _alarm(fp, fp.x1, "Alarm_EmergencyStop", 300)
    r = cli.get("/api/factory")
    assert r.status_code == 200, r.text
    d = r.json()
    assert sorted(m["name"] for m in d["machines"]) == ["ABC 1", "ABC 2"]
    assert [a["machine_name"] for a in d["alarms"]] == ["ABC 1"]
    assert d["alarms"][0]["label"] and d["alarms"][0]["machine_id"] == fp.a1


def test_totais_somam_as_maquinas(fp, client_as):
    d = client_as("tecnico").get("/api/factory").json()
    assert len(d["machines"]) == 3
    t = d["totals"]
    assert t["pieces"] == sum(m["pieces"] for m in d["machines"])
    assert t["bad"] == sum(m["bad"] for m in d["machines"])
    for k in ("availability", "performance", "quality", "oee"):
        assert t[k] is None or 0 <= t[k] <= 1.5
    assert {m["state"] for m in d["machines"]} <= {"produzindo", "parada", "alarme", "offline", "online", None}


def test_painel_precisa_de_login(fp):
    from tests.conftest import HttpsClient
    assert HttpsClient().get("/api/factory").status_code == 401
